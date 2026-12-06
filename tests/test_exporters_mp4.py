"""mp4 exporter: neutral plan → single file with ffmpeg."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.contract import StageContext
from pipeline.exporters.mp4 import Mp4Exporter
from pipeline.workdir import RunDir


def _config() -> SimpleNamespace:
    return SimpleNamespace(
        kind="edit",
        behavior={"version": 1},
        threads=1,
        llm=SimpleNamespace(enabled=False),
        retry=SimpleNamespace(max=1, backoff_sec=0.0),
    )


def _plan(source: str) -> dict:
    return {
        "version": 1,
        "source": {"media": [source], "fps": 30, "width": 320, "height": 240},
        "tracks": [
            {
                "id": "v1",
                "kind": "video",
                "segments": [
                    {"src": source, "src_in": 0.0, "src_out": 0.4, "timeline_in": 0.0},
                    {"src": source, "src_in": 0.4, "src_out": 0.9, "timeline_in": 0.4},
                ],
            },
            {
                "id": "a1",
                "kind": "audio",
                "segments": [{"src": source, "src_in": 0.0, "src_out": 0.9, "timeline_in": 0.0}],
            },
        ],
        "captions": [],
        "audio": {"target_lufs": -14, "true_peak_dbtp": -1},
        "meta": {},
    }


def test_render_mp4(tmp_path, media_file) -> None:
    run = RunDir.create(tmp_path / "work", "edit")
    mapping = run.link_inputs([media_file])
    ctx = StageContext(run=run, config=_config(), stage_name="export_mp4", kind="edit")
    result = Mp4Exporter().render(_plan(mapping[0]["path"]), ctx, options={})
    assert len(result.artifacts) == 1
    output = run.root / result.artifacts[0].path
    assert output.is_file() and output.stat().st_size > 0
    assert result.metrics["segments"] == 2
    duration = _probe_duration(output)
    assert duration == pytest.approx(0.9, abs=0.15)


def test_render_rejects_plan_without_video(tmp_path, media_file) -> None:
    from pipeline.errors import StageError

    run = RunDir.create(tmp_path / "work", "edit")
    mapping = run.link_inputs([media_file])
    plan = _plan(mapping[0]["path"])
    plan["tracks"] = [track for track in plan["tracks"] if track["kind"] == "audio"]
    ctx = StageContext(run=run, config=_config(), stage_name="export_mp4", kind="edit")
    with pytest.raises(StageError):
        Mp4Exporter().render(plan, ctx, options={})


def _probe_duration(path: Path) -> float:
    result = subprocess.run(  # noqa: S603 - test helper
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(result.stdout.strip())


def test_render_is_deterministic(tmp_path, media_file) -> None:
    run = RunDir.create(tmp_path / "work", "edit")
    mapping = run.link_inputs([media_file])
    ctx = StageContext(run=run, config=_config(), stage_name="export_mp4", kind="edit")
    plan = _plan(mapping[0]["path"])
    first = Mp4Exporter().render(plan, ctx, options={"name": "a.mp4"})
    second = Mp4Exporter().render(plan, ctx, options={"name": "b.mp4"})
    digest_first = hashlib.sha256((run.root / first.artifacts[0].path).read_bytes()).hexdigest()
    digest_second = hashlib.sha256((run.root / second.artifacts[0].path).read_bytes()).hexdigest()
    assert digest_first == digest_second
