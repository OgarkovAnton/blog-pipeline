"""Tests for the run directory, cache keys and manifest."""

from __future__ import annotations

import pytest

from pipeline.errors import ConfigError
from pipeline.workdir import RunDir, digest_files, stage_cache_key


def test_create_layout_and_manifest(work_dir) -> None:
    run = RunDir.create(work_dir, "edit", config_path=work_dir / "config.yaml", config_sha256="abc")
    assert run.run_id.startswith("edit-")
    for name in ("inputs", "ingest", "transcript", "edit", "export", "logs"):
        assert (run.root / name).is_dir()
    manifest = run.manifest_data
    assert manifest["schema"] == "run/v1"
    assert manifest["status"] == "running"
    assert manifest["config"]["sha256"] == "abc"
    assert (run.root / "run.json").is_file()


def test_rel_rejects_escape(work_dir) -> None:
    run = RunDir.create(work_dir, "edit")
    with pytest.raises(ConfigError):
        run.rel(work_dir.parent / "outside.txt")


def test_rel_posix(work_dir) -> None:
    run = RunDir.create(work_dir, "edit")
    nested = run.path("export", "video.mp4")
    assert run.rel(nested) == "export/video.mp4"


def test_link_inputs_mapping(work_dir, tmp_path) -> None:
    run = RunDir.create(work_dir, "edit")
    source = tmp_path / "a.mov"
    source.write_bytes(b"x")
    mapping = run.link_inputs([source])
    assert mapping[0]["path"] == "inputs/a.mov"
    assert (run.root / "inputs" / "a.mov").exists()
    assert run.inputs == mapping


def test_link_inputs_deduplicates_names(work_dir, tmp_path) -> None:
    run = RunDir.create(work_dir, "edit")
    first = tmp_path / "a.mov"
    second = tmp_path / "sub" / "a.mov"
    second.parent.mkdir()
    first.write_bytes(b"1")
    second.write_bytes(b"2")
    mapping = run.link_inputs([first, second])
    assert mapping[0]["path"] == "inputs/a.mov"
    assert mapping[1]["path"] == "inputs/a-2.mov"


def test_find_latest_matches_config(work_dir) -> None:
    first = RunDir.create(work_dir, "edit", config_sha256="sha-1")
    second = RunDir.create(work_dir, "edit", config_sha256="sha-1")
    RunDir.create(work_dir, "clip", config_sha256="sha-1")
    found = RunDir.find_latest(work_dir, "sha-1", "edit")
    assert found is not None
    assert found.run_id in {first.run_id, second.run_id}
    assert RunDir.find_latest(work_dir, "sha-2", "edit") is None
    assert RunDir.find_latest(work_dir, "sha-1", "avatar") is None


def test_record_stage_and_cache_lookup(work_dir) -> None:
    run = RunDir.create(work_dir, "edit")
    artifact = run.path("ingest", "media-info.json")
    artifact.write_text("{}", encoding="utf-8")
    run.record_stage(
        {
            "name": "ingest",
            "status": "ok",
            "cache_key": "key-1",
            "artifacts": [{"path": "ingest/media-info.json", "role": "media_info"}],
        }
    )
    assert run.stage_entry("ingest")["status"] == "ok"
    assert run.cached_stage("ingest", "key-1") is not None
    assert run.cached_stage("ingest", "key-2") is None
    artifact.unlink()
    assert run.cached_stage("ingest", "key-1") is None


def test_cleanup_intermediate_keeps_finals(work_dir) -> None:
    run = RunDir.create(work_dir, "edit")
    (run.path("ingest", "x.json")).write_text("{}", encoding="utf-8")
    (run.path("export", "video.mp4")).write_text("x", encoding="utf-8")
    (run.path("edit", "edit_plan.json")).write_text("{}", encoding="utf-8")
    removed = run.cleanup_intermediate()
    assert "ingest" in removed
    assert not run.path("ingest").exists()
    assert run.path("export", "video.mp4").is_file()
    assert run.path("edit", "edit_plan.json").is_file()
    assert run.path("logs").is_dir()


def test_cache_key_changes_with_inputs() -> None:
    base = {
        "name": "ingest",
        "version": "1",
        "kind": "edit",
        "behavior": {"a": 1},
        "options": {},
        "input_digests": {"inputs/a.mov": "abc"},
        "upstream_digests": {},
    }
    first = stage_cache_key(**base)
    changed = stage_cache_key(**{**base, "input_digests": {"inputs/a.mov": "def"}})
    assert first != changed


def test_digest_files(tmp_path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("hello", encoding="utf-8")
    digests = digest_files([path, tmp_path / "missing.txt"])
    assert len(digests[str(path)]) == 64
    assert digests[str(tmp_path / "missing.txt")] == "missing"
