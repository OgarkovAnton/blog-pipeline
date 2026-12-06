"""P2.1 avatar stages: script → tts → lipsync → compose (degradation paths).

No TTS/lip-sync models are required: engines are faked (shell stub in PATH) or
absent, in which case every stage degrades to a deterministic ffmpeg artifact.
Synthetic portrait/background are generated with ffmpeg in ``tmp_path``.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.contract import StageContext, StageReport
from pipeline.editplan import load_plan, timeline_duration
from pipeline.exporters.mp4 import Mp4Exporter
from pipeline.schemas import validate_behavior
from pipeline.stages.avatar.compose import Compose
from pipeline.stages.avatar.lipsync import DEGRADED_WARNING as LIPSYNC_DEGRADED
from pipeline.stages.avatar.lipsync import Lipsync
from pipeline.stages.avatar.script import Script
from pipeline.stages.avatar.tts import DEGRADED_WARNING as TTS_DEGRADED
from pipeline.stages.avatar.tts import Tts
from pipeline.workdir import RunDir

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe не установлены",
)

SCRIPT_TEXT = "Привет, мир! Это тест сценария."


# --- fixtures and helpers ---------------------------------------------------


def _behavior(**overrides) -> dict:
    data: dict = {
        "script": {"max_duration_sec": 60},
        "tts": {"engine": "piper", "voice": "ru_RU-irina-medium", "speed": 1.0},
        "lipsync": {"model": "sadtalker", "fps": 15},
        "compose": {"width": 320, "height": 240, "fps": 15, "fit": "cover"},
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key] = {**data[key], **value}
        else:
            data[key] = value
    behavior, _ = validate_behavior("avatar", data)
    return behavior


def _config(behavior: dict, *, llm_enabled: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        kind="avatar",
        behavior=behavior,
        sha256="a" * 64,
        threads=1,
        retry=SimpleNamespace(max=1, backoff_sec=0.0),
        llm=SimpleNamespace(
            enabled=llm_enabled,
            model="deepseek-chat",
            max_calls_per_run=20,
            timeout_sec=60.0,
            temperature=0.0,
            seed=0,
            api_key_env="DEEPSEEK_API_KEY",
            api_key=None,
        ),
    )


def _run_dir(tmp_path: Path) -> RunDir:
    return RunDir.create(tmp_path / "work", "avatar")


def _context(
    run: RunDir,
    *,
    behavior: dict | None = None,
    previous: dict[str, StageReport] | None = None,
    llm_enabled: bool = False,
) -> StageContext:
    return StageContext(
        run=run,
        config=_config(behavior or _behavior(), llm_enabled=llm_enabled),
        previous=previous or {},
        stage_name="test",
        kind="avatar",
    )


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True)


def _make_image(path: Path, color: str, size: str = "320x240") -> Path:
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c={color}:s={size}:duration=1", "-frames:v", "1", str(path)
    )
    return path


def _avatar_inputs(tmp_path: Path, *, background: bool = True) -> list[Path]:
    script = tmp_path / "script.md"
    script.write_text(SCRIPT_TEXT + "\n", encoding="utf-8")
    portrait = _make_image(tmp_path / "avatar.png", "0x2b5f8a")
    files = [script, portrait]
    if background:
        files.append(_make_image(tmp_path / "background.png", "0x101820", "320x240"))
    return files


def _probe(path: Path) -> dict:
    result = subprocess.run(  # noqa: S603 - test helper
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def _duration(path: Path) -> float:
    return float(_probe(path)["format"]["duration"])


def _script_report(ctx: StageContext) -> StageReport:
    return Script().run(ctx)


def _tts_report(ctx: StageContext, script_report: StageReport) -> StageReport:
    return Tts().run(ctx)


def _lipsync_report(ctx: StageContext, tts_report: StageReport) -> StageReport:
    return Lipsync().run(ctx)


# --- script -----------------------------------------------------------------


def test_script_deterministic_split_without_llm(tmp_path) -> None:
    run = _run_dir(tmp_path)
    run.link_inputs(_avatar_inputs(tmp_path))
    ctx = _context(run)

    report = _script_report(ctx)
    assert report.status == "ok"
    assert report.artifacts[0].path == "script/script.json"
    payload = json.loads((run.root / "script" / "script.json").read_text(encoding="utf-8"))

    assert payload["lang"] == "ru"
    assert payload["source"] == "deterministic"
    assert payload["model"] is None
    texts = [sentence["text"] for sentence in payload["sentences"]]
    pauses = [sentence["pause_after_ms"] for sentence in payload["sentences"]]
    assert texts == ["Привет,", "мир!", "Это тест сценария."]
    assert pauses == [150, 400, 400]
    assert all(sentence["emphasis"] == [] for sentence in payload["sentences"])
    assert [sentence["id"] for sentence in payload["sentences"]] == [0, 1, 2]
    assert payload["duration_estimate_sec"] == pytest.approx(
        sum(len(text) for text in texts) / 14 + 0.95, abs=0.01
    )
    assert report.metrics["source"] == "deterministic"


def test_script_llm_path_with_fake_client(tmp_path, monkeypatch) -> None:
    run = _run_dir(tmp_path)
    run.link_inputs(_avatar_inputs(tmp_path))
    ctx = _context(run, llm_enabled=True)

    class FakeLLM:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def complete_json(self, prompt, **kwargs):
            self.calls.append({"prompt": prompt, **kwargs})
            return SimpleNamespace(
                status="ok",
                data={
                    "lang": "ru",
                    "sentences": [
                        {"id": 0, "text": "Привет, мир!", "pause_after_ms": 500, "emphasis": [1]}
                    ],
                },
                reason=None,
                model="deepseek-chat",
            )

    fake = FakeLLM()
    monkeypatch.setattr(ctx, "llm", lambda: fake)
    report = Script().run(ctx)

    assert report.metrics["source"] == "llm"
    payload = json.loads((run.root / "script" / "script.json").read_text(encoding="utf-8"))
    assert payload["source"] == "llm"
    assert payload["model"] == "deepseek-chat"
    assert payload["sentences"] == [
        {"id": 0, "text": "Привет, мир!", "pause_after_ms": 500, "emphasis": [1]}
    ]
    assert fake.calls[0]["purpose"] == "script"
    assert fake.calls[0]["model"] == "deepseek-chat"
    assert "Привет, мир!" in fake.calls[0]["prompt"]


def test_script_truncates_to_max_duration(tmp_path) -> None:
    run = _run_dir(tmp_path)
    long_text = " ".join(["Это довольно длинное предложение для проверки лимита."] * 20)
    script = tmp_path / "script.md"
    script.write_text(long_text, encoding="utf-8")
    run.link_inputs([script])
    ctx = _context(run, behavior=_behavior(script={"max_duration_sec": 5}))

    report = Script().run(ctx)
    payload = json.loads((run.root / "script" / "script.json").read_text(encoding="utf-8"))
    assert report.metrics["truncated"] is True
    assert payload["duration_estimate_sec"] <= 5.0
    assert any("обрезан" in warning for warning in report.warnings)


def test_script_requires_text_input(tmp_path) -> None:
    from pipeline.errors import StageError

    run = _run_dir(tmp_path)
    run.link_inputs([_make_image(tmp_path / "avatar.png", "black")])
    ctx = _context(run)
    with pytest.raises(StageError, match="текстового входа"):
        Script().run(ctx)


def test_script_prefers_ingest_media_info(tmp_path) -> None:
    run = _run_dir(tmp_path)
    first = tmp_path / "first.md"
    first.write_text("Первый текст.", encoding="utf-8")
    second = tmp_path / "second.md"
    second.write_text("Второй текст.", encoding="utf-8")
    run.link_inputs([first, second])
    (run.root / "ingest" / "media-info.json").write_text(
        json.dumps({"files": [{"path": "inputs/second.md", "role": "text"}]}),
        encoding="utf-8",
    )

    Script().run(_context(run))
    payload = json.loads((run.root / "script" / "script.json").read_text(encoding="utf-8"))
    assert [sentence["text"] for sentence in payload["sentences"]] == ["Второй текст."]


# --- tts --------------------------------------------------------------------


@pytest.fixture()
def no_tts_engine(monkeypatch):
    from pipeline.stages.avatar import tts as tts_module

    monkeypatch.delenv("TTS_ENGINE", raising=False)
    monkeypatch.delenv("TTS_VOICE_PATH", raising=False)
    monkeypatch.delenv("TTS_VOICE_CONFIG", raising=False)
    monkeypatch.setattr(tts_module, "which", lambda name: None)
    return tts_module


def test_tts_degrades_to_silence_of_estimated_duration(tmp_path, no_tts_engine) -> None:
    run = _run_dir(tmp_path)
    run.link_inputs(_avatar_inputs(tmp_path))
    script_ctx = _context(run)
    script_report = _script_report(script_ctx)
    estimate = json.loads((run.root / "script" / "script.json").read_text(encoding="utf-8"))[
        "duration_estimate_sec"
    ]

    ctx = _context(run, previous={"script": script_report})
    report = Tts().run(ctx)

    assert TTS_DEGRADED in report.warnings
    assert report.metrics["degraded"] is True
    assert report.metrics["engine"] == "piper"
    voice = run.root / "tts" / "voice.wav"
    assert voice.is_file()
    assert _duration(voice) == pytest.approx(estimate, abs=0.1)
    audio = next(stream for stream in _probe(voice)["streams"] if stream["codec_type"] == "audio")
    assert audio["codec_name"] == "pcm_s24le"
    assert int(audio["sample_rate"]) == 48000
    assert report.artifacts[0].role == "voice"


def _fake_piper(bin_dir: Path) -> Path:
    binary = bin_dir / "piper"
    binary.write_text(
        "#!/bin/sh\n"
        'out=""\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--output_file" ]; then out="$2"; shift 2; else shift; fi\n'
        "done\n"
        "ffmpeg -y -hide_banner -loglevel error -f lavfi "
        '-i "sine=frequency=440:duration=0.2" -ar 22050 -ac 1 "$out"\n',
        encoding="utf-8",
    )
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return binary


def test_tts_real_piper_path_with_fake_binary(tmp_path, monkeypatch) -> None:
    from pipeline.stages.avatar import tts as tts_module

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_piper(bin_dir)
    voice_dir = tmp_path / "voices"
    voice_dir.mkdir()
    model = voice_dir / "ru_RU-irina-medium.onnx"
    model.write_bytes(b"fake-onnx")
    config = voice_dir / "ru_RU-irina-medium.onnx.json"
    config.write_text("{}", encoding="utf-8")

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.delenv("TTS_ENGINE", raising=False)
    monkeypatch.setenv("TTS_VOICE_PATH", str(model))
    monkeypatch.setenv("TTS_VOICE_CONFIG", str(config))

    run = _run_dir(tmp_path)
    run.link_inputs(_avatar_inputs(tmp_path))
    script_ctx = _context(run)
    script_report = _script_report(script_ctx)
    ctx = _context(run, previous={"script": script_report})
    report = Tts().run(ctx)

    assert report.metrics["degraded"] is False
    assert TTS_DEGRADED not in report.warnings
    assert report.metrics["engine"] == "piper"
    voice = run.root / "tts" / "voice.wav"
    assert voice.is_file()
    assert report.metrics["duration_sec"] == pytest.approx(_duration(voice), abs=0.01)
    assert report.metrics["duration_sec"] > 0
    audio = next(stream for stream in _probe(voice)["streams"] if stream["codec_type"] == "audio")
    assert audio["codec_name"] == "pcm_s24le"
    assert int(audio["sample_rate"]) == 48000
    assert tts_module.DEGRADED_WARNING == TTS_DEGRADED


# --- lipsync ----------------------------------------------------------------


def test_lipsync_degrades_to_static_portrait(tmp_path, no_tts_engine, monkeypatch) -> None:
    from pipeline.stages.avatar import lipsync as lipsync_module

    monkeypatch.delenv("LIPSYNC_MODEL", raising=False)
    monkeypatch.setattr(lipsync_module, "which", lambda name: None)

    run = _run_dir(tmp_path)
    run.link_inputs(_avatar_inputs(tmp_path))
    script_report = _script_report(_context(run))
    tts_report = _tts_report(_context(run, previous={"script": script_report}), script_report)
    voice_duration = _duration(run.root / "tts" / "voice.wav")

    report = _lipsync_report(_context(run, previous={"tts": tts_report}), tts_report)

    assert LIPSYNC_DEGRADED in report.warnings
    assert report.metrics["degraded"] is True
    assert report.metrics["model"] == "sadtalker"
    avatar = run.root / "lipsync" / "avatar.mp4"
    assert avatar.is_file()
    assert _duration(avatar) == pytest.approx(voice_duration, abs=0.2)
    video = next(stream for stream in _probe(avatar)["streams"] if stream["codec_type"] == "video")
    assert int(video["width"]) == 320
    assert int(video["height"]) == 240
    assert report.artifacts[0].role == "avatar_raw"
    assert report.metrics["offset_ms_estimate"] == 0.0


# --- compose ----------------------------------------------------------------


def _composed(tmp_path, monkeypatch) -> tuple[RunDir, StageReport, StageContext]:
    from pipeline.stages.avatar import lipsync as lipsync_module
    from pipeline.stages.avatar import tts as tts_module

    monkeypatch.delenv("TTS_ENGINE", raising=False)
    monkeypatch.delenv("LIPSYNC_MODEL", raising=False)
    monkeypatch.setattr(tts_module, "which", lambda name: None)
    monkeypatch.setattr(lipsync_module, "which", lambda name: None)

    run = _run_dir(tmp_path)
    run.link_inputs(_avatar_inputs(tmp_path))
    script_report = _script_report(_context(run))
    tts_report = _tts_report(_context(run, previous={"script": script_report}), script_report)
    lipsync_report = _lipsync_report(_context(run, previous={"tts": tts_report}), tts_report)
    ctx = _context(run, previous={"tts": tts_report, "lipsync": lipsync_report})
    report = Compose().run(ctx)
    return run, report, ctx


def test_compose_renders_scene_and_builds_plan(tmp_path, monkeypatch) -> None:
    run, report, ctx = _composed(tmp_path, monkeypatch)

    scene = run.root / "render" / "avatar_scene.mp4"
    assert scene.is_file()
    video = next(stream for stream in _probe(scene)["streams"] if stream["codec_type"] == "video")
    assert int(video["width"]) == 320
    assert int(video["height"]) == 240
    assert _duration(scene) == pytest.approx(report.metrics["duration_sec"], abs=0.2)

    plan = ctx.load_plan()
    assert plan["version"] == 1
    assert plan["source"] == {
        "media": ["render/avatar_scene.mp4"],
        "fps": 15,
        "width": 320,
        "height": 240,
    }
    assert plan["captions"] == []
    assert plan["audio"]["target_lufs"] == -14.0
    assert plan["meta"]["kind"] == "avatar"
    assert plan["meta"]["config_sha256"] == "a" * 64
    tracks = {track["id"]: track for track in plan["tracks"]}
    assert tracks["v1"]["kind"] == "video"
    assert tracks["a1"]["kind"] == "audio"
    assert tracks["v1"]["segments"][0]["src"] == "render/avatar_scene.mp4"
    assert tracks["a1"]["segments"][0]["src"] == "tts/voice.wav"
    assert tracks["a1"]["segments"][0]["timeline_in"] == 0.0
    assert timeline_duration(plan) == pytest.approx(report.metrics["duration_sec"], abs=0.01)
    assert report.artifacts[0].role == "video"
    assert (run.root / "edit" / "edit_plan.json").is_file()


def test_compose_plan_renders_through_mp4_exporter(tmp_path, monkeypatch) -> None:
    run, _, ctx = _composed(tmp_path, monkeypatch)
    result = Mp4Exporter().render(load_plan(run.root / "edit" / "edit_plan.json"), ctx, options={})
    output = run.root / result.artifacts[0].path
    assert output.is_file() and output.stat().st_size > 0
    assert _duration(output) == pytest.approx(
        timeline_duration(load_plan(run.root / "edit" / "edit_plan.json")), abs=0.25
    )


def test_compose_without_background_uses_color(tmp_path, monkeypatch) -> None:
    run = _run_dir(tmp_path)
    run.link_inputs(_avatar_inputs(tmp_path, background=False))
    script_report = _script_report(_context(run))
    tts_report = _tts_report(_context(run, previous={"script": script_report}), script_report)
    lipsync_report = _lipsync_report(_context(run, previous={"tts": tts_report}), tts_report)
    ctx = _context(run, previous={"tts": tts_report, "lipsync": lipsync_report})
    report = Compose().run(ctx)

    assert report.metrics["background"] == "color"
    scene = run.root / "render" / "avatar_scene.mp4"
    assert scene.is_file()
    assert report.metrics["width"] == 320
    assert ctx.load_plan()["source"]["media"] == ["render/avatar_scene.mp4"]


def test_compose_zoom_breathing_contain(tmp_path, monkeypatch) -> None:
    from pipeline.stages.avatar import lipsync as lipsync_module
    from pipeline.stages.avatar import tts as tts_module

    monkeypatch.delenv("TTS_ENGINE", raising=False)
    monkeypatch.delenv("LIPSYNC_MODEL", raising=False)
    monkeypatch.setattr(tts_module, "which", lambda name: None)
    monkeypatch.setattr(lipsync_module, "which", lambda name: None)

    run = _run_dir(tmp_path)
    run.link_inputs(_avatar_inputs(tmp_path))
    script_report = _script_report(_context(run))
    tts_report = _tts_report(_context(run, previous={"script": script_report}), script_report)
    lipsync_report = _lipsync_report(_context(run, previous={"tts": tts_report}), tts_report)
    behavior = _behavior(
        compose={
            "fit": "contain",
            "zoom": {"enabled": True, "amount": 0.05},
            "breathing": True,
        }
    )
    ctx = _context(
        run,
        behavior=behavior,
        previous={"tts": tts_report, "lipsync": lipsync_report},
    )
    report = Compose().run(ctx)

    assert report.metrics["fit"] == "contain"
    assert report.metrics["zoom"] is True
    assert report.metrics["breathing"] is True
    scene = run.root / "render" / "avatar_scene.mp4"
    assert scene.is_file()
    assert _duration(scene) == pytest.approx(report.metrics["duration_sec"], abs=0.2)
