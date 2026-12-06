"""Tests for run config loading and behaviour validation."""

from __future__ import annotations

import pytest

from pipeline.config import load_config
from pipeline.errors import ConfigError, InputError


def _write(tmp_path, body: str) -> object:
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _media(tmp_path, name: str = "a.mov") -> None:
    (tmp_path / name).write_bytes(b"fake")


BASE = """\
schema_version: 1
pipeline:
  kind: {kind}
common:
  work_dir: {work_dir}
  keep_intermediate: {keep}
inputs:
  - a.mov
"""


def test_edit_defaults(tmp_path, work_dir) -> None:
    _media(tmp_path)
    config = load_config(_write(tmp_path, BASE.format(kind="edit", work_dir=work_dir, keep="true")))
    assert config.kind == "edit"
    assert config.export_target == "capcut"
    assert config.keep_intermediate is True
    assert config.behavior["cut"]["min_segment_sec"] == 1.0
    assert config.behavior["duplicate_pick"]["splice_quality"]["min_match_score"] == 0.6
    assert config.behavior["audio"]["target_lufs"] == -14.0
    assert config.llm.enabled is True
    assert config.llm.max_calls_per_run == 20
    assert config.inputs and config.inputs[0].name == "a.mov"
    assert config.work_dir == work_dir.resolve()


def test_clip_and_avatar_defaults(tmp_path, work_dir) -> None:
    _media(tmp_path)
    clip = load_config(_write(tmp_path, BASE.format(kind="clip", work_dir=work_dir, keep="true")))
    assert clip.export_target == "mp4"
    assert clip.behavior["mix"]["ducking"]["depth_db"] == -18.0
    assert clip.behavior["clip"]["duration_sec"] == "auto"
    avatar = load_config(
        _write(tmp_path, BASE.format(kind="avatar", work_dir=work_dir, keep="true"))
    )
    assert avatar.behavior["lipsync"]["model"] == "sadtalker"
    assert avatar.behavior["compose"]["fps"] == 30


def test_unknown_kind(tmp_path, work_dir) -> None:
    _media(tmp_path)
    with pytest.raises(ConfigError, match="kind"):
        load_config(_write(tmp_path, BASE.format(kind="cartoon", work_dir=work_dir, keep="true")))


def test_wrong_schema_version(tmp_path, work_dir) -> None:
    _media(tmp_path)
    body = BASE.format(kind="edit", work_dir=work_dir, keep="true").replace(
        "schema_version: 1", "schema_version: 2"
    )
    with pytest.raises(ConfigError, match="schema_version"):
        load_config(_write(tmp_path, body))


def test_invalid_export_target(tmp_path, work_dir) -> None:
    _media(tmp_path)
    # edit allows capcut/fcpxml/edl/mp4, avatar — only mp4/capcut
    body = BASE.format(kind="avatar", work_dir=work_dir, keep="true") + "export:\n  target: edl\n"
    with pytest.raises(ConfigError, match="не поддерживается"):
        load_config(_write(tmp_path, body))


def test_inline_behavior_override(tmp_path, work_dir) -> None:
    _media(tmp_path)
    body = BASE.format(kind="edit", work_dir=work_dir, keep="true") + (
        "edit:\n  cut:\n    min_segment_sec: 2.0\n  export:\n    target: mp4\n"
    )
    config = load_config(_write(tmp_path, body))
    assert config.behavior["cut"]["min_segment_sec"] == 2.0
    assert config.behavior["cut"]["keep_tail_sec"] == 0.25
    assert config.export_target == "mp4"


def test_behavior_file(tmp_path, work_dir) -> None:
    _media(tmp_path)
    (tmp_path / "editing_behavior.yaml").write_text(
        "version: 1\nexport:\n  target: fcpxml\nspeed:\n  factor: 1.2\n", encoding="utf-8"
    )
    body = BASE.format(kind="edit", work_dir=work_dir, keep="true")
    body = body.replace("inputs:", "edit:\n  behavior_file: editing_behavior.yaml\ninputs:")
    config = load_config(_write(tmp_path, body))
    assert config.behavior_source == "editing_behavior.yaml"
    assert config.behavior["speed"]["factor"] == 1.2
    assert config.export_target == "fcpxml"


def test_missing_inputs(tmp_path, work_dir) -> None:
    _media(tmp_path)
    body = BASE.format(kind="edit", work_dir=work_dir, keep="true").replace("  - a.mov", "")
    with pytest.raises(InputError):
        load_config(_write(tmp_path, body))


def test_input_directory_and_glob(tmp_path, work_dir) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "one.mp4").write_bytes(b"1")
    (tmp_path / "src" / "two.mov").write_bytes(b"2")
    (tmp_path / "src" / "notes.txt").write_bytes(b"3")
    body = BASE.format(kind="edit", work_dir=work_dir, keep="true").replace("  - a.mov", "  - src/")
    config = load_config(_write(tmp_path, body))
    assert [path.name for path in config.inputs] == ["one.mp4", "two.mov"]


def test_cli_inputs_override_config(tmp_path, work_dir) -> None:
    _media(tmp_path)
    _media(tmp_path, "b.mov")
    body = BASE.format(kind="edit", work_dir=work_dir, keep="true")
    config = load_config(_write(tmp_path, body), inputs=["b.mov"])
    assert [path.name for path in config.inputs] == ["b.mov"]


def test_work_dir_override(tmp_path) -> None:
    _media(tmp_path)
    other = tmp_path / "elsewhere"
    body = BASE.format(kind="edit", work_dir=tmp_path / "work", keep="true")
    config = load_config(_write(tmp_path, body), work_dir=other)
    assert config.work_dir == other.resolve()


def test_unknown_behavior_key_warns(tmp_path, work_dir) -> None:
    _media(tmp_path)
    body = BASE.format(kind="edit", work_dir=work_dir, keep="true") + (
        "edit:\n  cut:\n    min_segment_sec: 1.5\n  typo_block: 1\n"
    )
    config = load_config(_write(tmp_path, body))
    assert any("typo_block" in warning for warning in config.warnings)
