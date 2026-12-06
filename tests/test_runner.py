"""Runner behaviour: stage isolation, cache, exit codes (shared.md §3–§5)."""

from __future__ import annotations

import pytest

from pipeline import runner as runner_mod
from pipeline.config import load_config
from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError


class Alpha(Stage):
    name = "alpha"
    kind = "edit"
    version = "1"

    def run(self, ctx: StageContext) -> StageReport:
        path = ctx.path("ingest", "alpha.txt")
        path.write_text("alpha", encoding="utf-8")
        return ctx.report(artifacts=[ctx.artifact(path, "alpha")], metrics={"value": 1})


class Beta(Stage):
    name = "beta"
    kind = "edit"
    version = "1"
    requires = ("alpha",)
    fail = False

    def run(self, ctx: StageContext) -> StageReport:
        if self.fail:
            raise StageError("искусственный сбой")
        source = ctx.upstream_artifact("alpha", "alpha")
        path = ctx.path("export", "beta.txt")
        path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        return ctx.report(artifacts=[ctx.artifact(path, "beta")])


@pytest.fixture()
def fake_stages(monkeypatch) -> dict[str, type[Stage]]:
    classes: dict[str, type[Stage]] = {"alpha": Alpha, "beta": Beta}
    monkeypatch.setattr(
        runner_mod.pipelines_pkg, "resolve_stages", lambda kind, target: ["alpha", "beta"]
    )
    monkeypatch.setattr(runner_mod, "load_stages", lambda **kwargs: {})
    monkeypatch.setattr(runner_mod, "get_stage", lambda name, kind=None: classes.get(name))
    monkeypatch.setattr(Beta, "fail", False)
    return classes


def _config(edit_config):
    return load_config(edit_config)


def test_run_success_and_manifest(edit_config, fake_stages) -> None:
    outcome = runner_mod.run_pipeline(_config(edit_config), fresh=True, echo=lambda message: None)
    assert outcome.exit_code == 0
    assert outcome.status == "ok"
    entry = outcome.run.stage_entry("alpha")
    assert entry and entry["status"] == "ok"
    assert entry["metrics"] == {"value": 1}
    assert (outcome.run.root / "export" / "beta.txt").is_file()
    assert outcome.run.manifest_data["status"] == "ok"


def test_second_run_uses_stage_cache(edit_config, fake_stages) -> None:
    first = runner_mod.run_pipeline(_config(edit_config), fresh=True, echo=lambda message: None)
    alpha_path = first.run.root / "ingest" / "alpha.txt"
    stamp = alpha_path.stat().st_mtime_ns
    second = runner_mod.run_pipeline(_config(edit_config), echo=lambda message: None)
    assert second.run.run_id == first.run.run_id
    assert second.exit_code == 0
    assert alpha_path.stat().st_mtime_ns == stamp
    assert {entry["name"]: entry["status"] for entry in second.stages} == {
        "alpha": "skip",
        "beta": "skip",
    }


def test_stage_failure_is_partial_success(edit_config, fake_stages) -> None:
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(Beta, "fail", True)
    try:
        outcome = runner_mod.run_pipeline(
            _config(edit_config), fresh=True, echo=lambda message: None
        )
    finally:
        monkeypatch.undo()
    assert outcome.exit_code == 3
    assert outcome.status == "failed"
    assert outcome.stopped_at == "beta"
    entry = outcome.run.stage_entry("beta")
    assert entry["status"] == "failed"
    assert entry["errors"] and "искусственный сбой" in entry["errors"][0]
    assert outcome.run.manifest_data["status"] == "failed"


def test_from_stage_skips_previous(edit_config, fake_stages) -> None:
    first = runner_mod.run_pipeline(_config(edit_config), fresh=True, echo=lambda message: None)
    alpha_before = first.run.stage_entry("alpha")["finished_at"]
    outcome = runner_mod.run_pipeline(
        _config(edit_config), from_stage="beta", force=True, echo=lambda message: None
    )
    assert outcome.run.run_id == first.run.run_id
    assert outcome.run.stage_entry("alpha")["finished_at"] == alpha_before
    assert outcome.run.stage_entry("beta")["status"] == "ok"


def test_unknown_stage_rejected(edit_config, fake_stages) -> None:
    from pipeline.errors import ConfigError

    with pytest.raises(ConfigError, match="неизвестный этап"):
        runner_mod.run_pipeline(_config(edit_config), from_stage="gamma", echo=lambda message: None)


def test_warnings_make_partial(edit_config, fake_stages, monkeypatch) -> None:
    class Noisy(Beta):
        def run(self, ctx: StageContext) -> StageReport:
            report = super().run(ctx)
            report.warnings.append("предупреждение теста")
            return report

    monkeypatch.setattr(
        runner_mod, "get_stage", lambda name, kind=None: {"alpha": Alpha, "beta": Noisy}.get(name)
    )
    outcome = runner_mod.run_pipeline(_config(edit_config), fresh=True, echo=lambda message: None)
    assert outcome.exit_code == 3
    assert outcome.status == "partial"
    assert any("предупреждение теста" in warning for warning in outcome.warnings)


def test_input_change_creates_new_run(edit_config, fake_stages, monkeypatch) -> None:
    first = runner_mod.run_pipeline(_config(edit_config), fresh=True, echo=lambda message: None)
    config = _config(edit_config)
    second_input = config.inputs[0].parent / "second.mov"
    second_input.write_bytes(b"another source")
    config.inputs = config.inputs + [second_input]
    messages: list[str] = []
    second = runner_mod.run_pipeline(config, echo=messages.append)
    assert second.run.run_id != first.run.run_id
    assert any("набор входов изменился" in message for message in messages)
