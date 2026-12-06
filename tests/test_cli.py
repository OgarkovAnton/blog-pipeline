"""CLI entry point: exit codes and JSON output (shared.md §3)."""

from __future__ import annotations

import json

from pipeline.cli import main


def test_stages_json(capsys) -> None:
    assert main(["stages", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {item["kind"] for item in payload["pipelines"]} == {"edit", "clip", "avatar"}
    names = {row["name"] for row in payload["stages"]}
    assert "export_mp4" in names


def test_stages_human(capsys) -> None:
    assert main(["stages"]) == 0
    out = capsys.readouterr().out
    assert "Редактирование видео" in out
    assert "behavior_load" in out


def test_doctor_json(capsys) -> None:
    code = main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code in (0, 3)
    assert "checks" in payload
    assert isinstance(payload["checks"], list)


def test_run_missing_config(tmp_path, capsys) -> None:
    assert main(["run", str(tmp_path / "nope.yaml")]) == 2
    assert "ошибка" in capsys.readouterr().err


def test_regen_missing_plan(tmp_path) -> None:
    assert main(["regen", "--from", str(tmp_path / "nope.json"), "--target", "capcut"]) == 2


def test_convert_unsupported_extension(tmp_path) -> None:
    source = tmp_path / "project.docx"
    source.write_bytes(b"x")
    assert main(["convert", "--from", str(source), "--to", "capcut"]) == 2


def test_unknown_kind_in_config(tmp_path, capsys) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        "schema_version: 1\npipeline:\n  kind: cartoon\ninputs:\n  - a.mov\n", encoding="utf-8"
    )
    (tmp_path / "a.mov").write_bytes(b"x")
    assert main(["run", str(config)]) == 2
    assert "kind" in capsys.readouterr().err
