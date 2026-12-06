"""Shared pytest fixtures: import path, synthetic media, configs."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture()
def work_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "work"
    directory.mkdir()
    return directory


@pytest.fixture()
def media_file(tmp_path: Path) -> Path:
    """1-second 320x240 mp4 with a sine tone; skipped when ffmpeg is absent."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg не установлен")
    path = tmp_path / "sample.mp4"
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
            "testsrc=size=320x240:rate=30:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture()
def edit_config(tmp_path: Path, media_file: Path) -> Path:
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                "schema_version: 1",
                "pipeline:",
                "  kind: edit",
                "common:",
                f"  work_dir: {tmp_path / 'work'}",
                "  keep_intermediate: true",
                "llm:",
                "  enabled: false",
                "inputs:",
                f"  - {media_file.name}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return config
