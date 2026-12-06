"""ffmpeg/ffprobe helpers: probe, silence, loudness, normalisation, SRT."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from pipeline.media.ffmpeg import (
    extract_audio,
    loudness,
    normalize_loudness,
    probe,
    silences,
    srt_timestamp,
    wav_duration,
)


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("ffmpeg/ffprobe не установлены")


@pytest.fixture()
def tone_with_silence(tmp_path: Path) -> Path:
    """2 s mono WAV: 1 s 440 Hz tone + 1 s digital silence."""
    _require_ffmpeg()
    path = tmp_path / "tone-silence.wav"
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


@pytest.fixture()
def digital_silence(tmp_path: Path) -> Path:
    """1 s of digital silence (anullsrc) — the degraded-TTS case from e2e."""
    _require_ffmpeg()
    path = tmp_path / "digital-silence.wav"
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


def test_probe_video(media_file: Path) -> None:
    info = probe(media_file)
    assert info["duration_sec"] == pytest.approx(1.0, abs=0.15)
    assert info["fps"] == pytest.approx(30.0, abs=0.1)
    assert (info["width"], info["height"]) == (320, 240)
    assert info["codec_video"] == "h264"
    assert info["codec_audio"] == "aac"
    assert info["has_video"] is True
    assert info["has_audio"] is True
    assert info["container"] == "mp4"


def test_probe_missing_file_raises(tmp_path: Path) -> None:
    from pipeline.errors import StageError

    with pytest.raises(StageError, match="не найден"):
        probe(tmp_path / "absent.mp4")


def test_srt_timestamp() -> None:
    assert srt_timestamp(0) == "00:00:00,000"
    assert srt_timestamp(12.345) == "00:00:12,345"
    assert srt_timestamp(3661.5) == "01:01:01,500"


def test_silences_find_digital_silence(tone_with_silence: Path) -> None:
    spans = silences(tone_with_silence, noise_db=-35, min_silence_sec=0.3)
    assert len(spans) == 1
    start, end = spans[0]
    assert start == pytest.approx(1.0, abs=0.1)
    assert end == pytest.approx(2.0, abs=0.1)


def test_loudness_and_normalize(tone_with_silence: Path, tmp_path: Path) -> None:
    measured = loudness(tone_with_silence)
    assert measured["lufs"] < -18
    assert measured["true_peak"] < 0

    output = tmp_path / "normalized.wav"
    result = normalize_loudness(tone_with_silence, output, target_lufs=-14, true_peak=-1)
    assert output.is_file() and output.stat().st_size > 0
    assert result["lufs_out"] == pytest.approx(-14.0, abs=1.0)
    assert result["lufs_in"] == pytest.approx(measured["lufs"], abs=0.5)
    assert result["gain_db"] > 0
    info = probe(output)
    assert info["codec_audio"] == "pcm_s24le"
    assert info["duration_sec"] == pytest.approx(2.0, abs=0.1)


def test_loudness_digital_silence(digital_silence: Path, tmp_path: Path) -> None:
    measured = loudness(digital_silence)
    assert measured["silent"] is True
    assert measured["lufs"] is None
    assert measured["true_peak"] is None


def test_normalize_digital_silence_skips_loudnorm(digital_silence: Path, tmp_path: Path) -> None:
    output = tmp_path / "silent-normalized.wav"
    result = normalize_loudness(digital_silence, output, target_lufs=-14, true_peak=-1)
    assert result["silent"] is True
    assert result["degraded"] is True
    assert result["lufs_in"] is None and result["lufs_out"] is None
    assert result["gain_db"] == 0.0
    assert output.is_file() and output.stat().st_size > 0
    info = probe(output)
    assert info["codec_audio"] == "pcm_s24le"
    assert info["duration_sec"] == pytest.approx(1.0, abs=0.1)


def test_extract_audio(media_file: Path, tmp_path: Path) -> None:
    output = tmp_path / "audio16k.wav"
    extract_audio(media_file, output, sample_rate=16000, channels=1)
    info = probe(output)
    assert info["has_audio"] is True
    assert info["has_video"] is False
    assert info["codec_audio"] == "pcm_s16le"
    assert info["duration_sec"] == pytest.approx(1.0, abs=0.2)
    assert wav_duration(output) == pytest.approx(1.0, abs=0.15)
