"""Shared runtime stages: ingest, transcribe, silence, normalize, speed, captions, eye_line."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.contract import StageContext
from pipeline.editplan import save_plan
from pipeline.errors import StageError
from pipeline.schemas import validate_behavior
from pipeline.stages.common import eye_line as eye_line_mod
from pipeline.stages.common import transcribe as transcribe_mod
from pipeline.stages.common.captions import Captions
from pipeline.stages.common.eye_line import EyeLine
from pipeline.stages.common.ingest import Ingest
from pipeline.stages.common.normalize import Normalize
from pipeline.stages.common.silence import Silence
from pipeline.stages.common.speed import Speed
from pipeline.stages.common.transcribe import Transcribe
from pipeline.util import atomic_write_json, read_json
from pipeline.workdir import RunDir


def _ctx(
    tmp_path: Path,
    *,
    kind: str = "edit",
    files: list[Path] | None = None,
) -> StageContext:
    run = RunDir.create(tmp_path / "work", kind)
    if files:
        run.link_inputs(files)
    behavior, _ = validate_behavior(kind, {})
    config = SimpleNamespace(
        kind=kind,
        behavior=behavior,
        threads=1,
        llm=SimpleNamespace(enabled=False),
    )
    return StageContext(run=run, config=config, stage_name="test", kind=kind)


def _plan(source: str, duration: float = 1.0) -> dict:
    return {
        "version": 1,
        "source": {"media": [source], "fps": 30, "width": 320, "height": 240},
        "tracks": [
            {
                "id": "v1",
                "kind": "video",
                "muted": False,
                "segments": [
                    {
                        "src": source,
                        "src_in": 0.0,
                        "src_out": duration,
                        "timeline_in": 0.0,
                        "speed": 1.0,
                    }
                ],
            },
            {
                "id": "a1",
                "kind": "audio",
                "muted": False,
                "segments": [
                    {
                        "src": source,
                        "src_in": 0.0,
                        "src_out": duration,
                        "timeline_in": 0.0,
                        "speed": 1.0,
                        "volume_db": 0.0,
                    }
                ],
            },
        ],
        "captions": [],
        "audio": {"target_lufs": -14.0, "true_peak_dbtp": -1.0},
        "meta": {},
    }


def _write_transcript(ctx: StageContext, segments: list[dict]) -> None:
    atomic_write_json(
        ctx.path("transcript", "transcript.json"),
        {
            "lang": "ru",
            "duration_sec": 2.0,
            "segments": segments,
            "engine": {"name": "test", "version": "1"},
            "model": "test",
        },
    )


def _silent_audio(tmp_path: Path) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg не установлен")
    path = tmp_path / "voice.wav"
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
            "sine=frequency=440:duration=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono:d=1",
            "-filter_complex",
            "[0:a][1:a]concat=n=2:v=0:a=1[out]",
            "-map",
            "[out]",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
    )
    return path


def _digital_silence(tmp_path: Path) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg не установлен")
    path = tmp_path / "silence.wav"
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
            "anullsrc=r=48000:cl=stereo",
            "-t",
            "1",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
    )
    return path


# -- ingest ------------------------------------------------------------------


def test_ingest_media_info(tmp_path: Path, media_file: Path) -> None:
    ctx = _ctx(tmp_path, files=[media_file])
    report = Ingest().run(ctx)
    assert report.status == "ok"
    payload = read_json(ctx.path("ingest", "media-info.json"))
    assert payload["count"] == 1
    entry = payload["files"][0]
    assert entry["src"] == "inputs/sample.mp4"
    assert entry["path"] == "ingest/sample.mp4"
    assert entry["role"] == "video"
    assert entry["codec_video"] == "h264"
    assert entry["codec_audio"] == "aac"
    assert entry["has_audio"] is True
    assert entry["normalized"] is False
    assert entry["duration_sec"] == pytest.approx(1.0, abs=0.2)
    assert ctx.path("ingest", "sample.mp4").exists()
    assert {"media_info", "media"} <= {artifact.role for artifact in report.artifacts}

    Ingest().run(ctx)  # deterministic rerun: one entry, same stable schema
    assert read_json(ctx.path("ingest", "media-info.json"))["count"] == 1


def test_ingest_classifies_text_and_image(tmp_path: Path) -> None:
    script = tmp_path / "script.md"
    script.write_text("текст сценария", encoding="utf-8")
    image = tmp_path / "avatar.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    ctx = _ctx(tmp_path, kind="avatar", files=[script, image])
    Ingest().run(ctx)
    payload = read_json(ctx.path("ingest", "media-info.json"))
    roles = {entry["role"] for entry in payload["files"]}
    assert roles == {"text", "image"}
    for entry in payload["files"]:
        assert entry["duration_sec"] is None
        assert entry["normalized"] is False
        assert ctx.run.resolve(entry["path"]).exists()


def test_ingest_transcodes_foreign_container(tmp_path: Path, media_file: Path) -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg не установлен")
    mkv = tmp_path / "sample.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(media_file),
            "-c",
            "copy",
            str(mkv),
        ],
        check=True,
    )
    ctx = _ctx(tmp_path, files=[mkv])
    Ingest().run(ctx)
    entry = read_json(ctx.path("ingest", "media-info.json"))["files"][0]
    assert entry["normalized"] is True
    assert entry["path"] == "ingest/sample.mp4"
    normalized = ctx.run.resolve(entry["path"])
    assert normalized.is_file() and not normalized.is_symlink()
    assert entry["codec_video"] == "h264"


# -- transcribe --------------------------------------------------------------


def test_transcribe_degrades_without_whisper(tmp_path: Path, media_file: Path, monkeypatch) -> None:
    ctx = _ctx(tmp_path, files=[media_file])
    Ingest().run(ctx)
    monkeypatch.setattr(transcribe_mod, "which", lambda name: None)
    report = Transcribe().run(ctx)
    assert report.status == "ok"
    payload = read_json(ctx.path("transcript", "transcript.json"))
    assert payload["segments"] == []
    assert payload["engine"]["name"] == "unavailable"
    assert report.warnings and "транскрипция недоступна" in report.warnings[0]
    srt = ctx.path("transcript", "transcript.srt")
    assert srt.is_file() and srt.read_text(encoding="utf-8") == ""


# -- silence -----------------------------------------------------------------


def test_silence_map(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, files=[_silent_audio(tmp_path)])
    Ingest().run(ctx)
    report = Silence().run(ctx)
    payload = read_json(ctx.path("edit", "silences.json"))
    assert report.status == "ok"
    assert payload["duration_sec"] == pytest.approx(2.0, abs=0.2)
    assert len(payload["silences"]) == 1
    assert payload["silences"][0]["start"] == pytest.approx(1.0, abs=0.2)
    assert payload["silences"][0]["duration"] == pytest.approx(1.0, abs=0.2)
    assert payload["speech"][0]["start"] == 0.0
    assert payload["params"]["noise_db"] == -35.0
    assert payload["params"]["min_silence_sec"] == 0.4


# -- normalize ---------------------------------------------------------------


def test_normalize_applies_gain_to_plan(tmp_path: Path, media_file: Path) -> None:
    ctx = _ctx(tmp_path, files=[media_file])
    Ingest().run(ctx)
    save_plan(ctx.plan_path(), _plan("inputs/sample.mp4"))
    report = Normalize().run(ctx)
    assert report.status == "ok"
    assert report.metrics["applied"] is True
    assert abs(report.metrics["gain_db"]) > 0.1
    assert report.metrics["lufs_in"] is not None

    plan = ctx.load_plan()
    assert report.metrics["segments"] == 2
    assert (plan["meta"]["normalization"]["applied"]) is True
    audio = next(track for track in plan["tracks"] if track["id"] == "a1")
    video = next(track for track in plan["tracks"] if track["id"] == "v1")
    assert audio["segments"][0]["volume_db"] == pytest.approx(report.metrics["gain_db"], abs=0.01)
    assert video["segments"][0]["volume_db"] == pytest.approx(report.metrics["gain_db"], abs=0.01)
    assert not any(track["id"] == "a_norm" for track in plan["tracks"])


def test_normalize_is_idempotent(tmp_path: Path, media_file: Path) -> None:
    ctx = _ctx(tmp_path, files=[media_file])
    Ingest().run(ctx)
    save_plan(ctx.plan_path(), _plan("inputs/sample.mp4"))
    Normalize().run(ctx)
    first = ctx.load_plan()["meta"]["normalization"]["gain_db"]
    second = Normalize().run(ctx)
    assert second.status == "skip"
    assert ctx.load_plan()["meta"]["normalization"]["gain_db"] == first


def test_normalize_digital_silence_is_warning(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, files=[_digital_silence(tmp_path)])
    Ingest().run(ctx)
    source = ctx.run.inputs[0]["path"]
    save_plan(ctx.plan_path(), _plan(source))
    report = Normalize().run(ctx)
    assert report.status == "ok"
    assert report.metrics["silent"] is True
    assert report.metrics["degraded"] is True
    assert report.metrics["lufs_in"] is None
    assert report.warnings and "цифровая тишина" in report.warnings[0]
    plan = ctx.load_plan()
    assert plan["meta"]["normalization"]["silent"] is True
    assert plan["meta"]["normalization"]["gain_db"] == 0.0


def test_normalize_avatar_degraded_tts_is_warning(tmp_path: Path) -> None:
    """P2 e2e regression: degraded TTS writes digital silence into tts/voice.wav."""
    source = _digital_silence(tmp_path)
    ctx = _ctx(tmp_path, kind="avatar")
    voice = ctx.ensure_dir("tts") / "voice.wav"
    shutil.copy2(source, voice)
    save_plan(ctx.plan_path(), _plan("tts/voice.wav"))
    report = Normalize().run(ctx)
    assert report.status == "ok"
    assert report.metrics["degraded"] is True
    assert report.warnings and "цифровая тишина" in report.warnings[0]


def test_normalize_without_audio_is_warning(tmp_path: Path) -> None:
    text = tmp_path / "script.md"
    text.write_text("нет аудио", encoding="utf-8")
    ctx = _ctx(tmp_path, kind="avatar", files=[text])
    report = Normalize().run(ctx)
    assert report.status == "ok"
    assert report.metrics["applied"] is False
    assert report.warnings
    assert not ctx.path("render", "audio_normalized.wav").exists()


# -- speed -------------------------------------------------------------------


def test_speed_is_applied_once(tmp_path: Path, media_file: Path) -> None:
    ctx = _ctx(tmp_path, files=[media_file])
    save_plan(ctx.plan_path(), _plan("inputs/sample.mp4"))
    first = Speed().run(ctx)
    assert first.status == "ok"
    assert first.metrics["factor"] == pytest.approx(1.05)
    assert first.metrics["segments"] == 2
    plan = ctx.load_plan()
    assert [segment["speed"] for track in plan["tracks"] for segment in track["segments"]] == [
        pytest.approx(1.05),
        pytest.approx(1.05),
    ]
    assert plan["meta"]["applied_stages"] == ["speed"]

    second = Speed().run(ctx)
    assert second.status == "skip"
    plan = ctx.load_plan()
    assert [segment["speed"] for track in plan["tracks"] for segment in track["segments"]] == [
        pytest.approx(1.05),
        pytest.approx(1.05),
    ]


def test_speed_requires_plan(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    with pytest.raises(StageError, match="edit_plan"):
        Speed().run(ctx)


# -- captions ----------------------------------------------------------------


def test_captions_from_transcript(tmp_path: Path, media_file: Path) -> None:
    ctx = _ctx(tmp_path, files=[media_file])
    save_plan(ctx.plan_path(), _plan("inputs/sample.mp4"))
    _write_transcript(
        ctx,
        [
            {"id": 0, "start": 0.0, "end": 1.0, "text": "Привет"},
            {"id": 1, "start": 1.2, "end": 2.0, "text": "мир"},
        ],
    )
    report = Captions().run(ctx)
    assert report.status == "ok"
    srt = ctx.path("export", "captions.srt").read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:01,000" in srt
    assert "Привет" in srt
    plan = ctx.load_plan()
    assert plan["captions"][0] == {"start": 0.0, "end": 1.0, "text": "Привет"}
    text_track = next(track for track in plan["tracks"] if track["id"] == "t1")
    assert text_track["kind"] == "text"
    assert text_track["caption_style"] == "capcut_text_track"
    assert {"srt", "edit_plan"} <= {artifact.role for artifact in report.artifacts}


def test_captions_disabled_for_clip_is_skip(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, kind="clip")
    ctx.behavior["clip"]["captions"]["enabled"] = False
    report = Captions().run(ctx)
    assert report.status == "skip"
    assert not ctx.path("export", "captions.srt").exists()


def test_captions_without_transcript_or_audio_is_skip(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, kind="avatar")
    ctx.behavior["captions"]["enabled"] = True
    report = Captions().run(ctx)
    assert report.status == "skip"
    assert report.warnings and "субтитры не созданы" in report.warnings[0]


# -- eye_line ----------------------------------------------------------------


def test_eye_line_degrades_without_detector(tmp_path: Path, media_file: Path, monkeypatch) -> None:
    ctx = _ctx(tmp_path, files=[media_file])
    Ingest().run(ctx)
    _write_transcript(
        ctx,
        [
            {"id": 0, "start": 0.0, "end": 0.4, "text": "раз"},
            {"id": 1, "start": 0.6, "end": 1.0, "text": "два"},
        ],
    )
    monkeypatch.setattr(eye_line_mod, "_build_detector", lambda: None)
    report = EyeLine().run(ctx)
    assert report.status == "ok"
    payload = read_json(ctx.path("edit", "eye_line.json"))
    assert payload["method"] == "unavailable"
    assert payload["cuts"] == []
    assert report.warnings and "детектор" in report.warnings[0]


def test_eye_line_with_custom_detector(tmp_path: Path, media_file: Path, monkeypatch) -> None:
    class FakeDetector:
        method = "fake"
        version = "0"

        def detect(self, path: Path) -> list[float]:
            return [0.45]

    ctx = _ctx(tmp_path, files=[media_file])
    Ingest().run(ctx)
    _write_transcript(
        ctx,
        [
            {"id": 0, "start": 0.0, "end": 0.4, "text": "раз"},
            {"id": 1, "start": 0.6, "end": 1.0, "text": "два"},
        ],
    )
    monkeypatch.setattr(eye_line_mod, "_build_detector", lambda: FakeDetector())
    report = EyeLine().run(ctx)
    payload = read_json(ctx.path("edit", "eye_line.json"))
    assert payload["method"] == "fake"
    assert len(payload["cuts"]) == 1
    cut = payload["cuts"][0]
    assert cut["time"] == pytest.approx(0.6, abs=0.05)
    assert cut["face_center_x"] == pytest.approx(0.45)
    assert cut["shift_percent"] == 0.0
    assert cut["risky"] is False
    assert report.metrics["cuts"] == 1


def test_whisper_offsets_are_milliseconds() -> None:
    from pipeline.stages.common.transcribe import _seconds

    assert _seconds(500) == pytest.approx(0.5)
    assert _seconds(1200) == pytest.approx(1.2)
    assert _seconds("00:00:01.250") == pytest.approx(1.25)


def test_captions_and_exports_depend_on_the_plan() -> None:
    from pipeline.stages.common.captions import Captions
    from pipeline.stages.export_mp4 import ExportMp4

    assert "timeline_build" in Captions.requires and "compose" in Captions.requires
    assert "timeline_build" in ExportMp4.requires and "compose" in ExportMp4.requires
