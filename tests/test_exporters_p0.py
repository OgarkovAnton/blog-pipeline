"""P0 exporters: EDL, FCPXML, CapCut adapter and FCPXML import."""

from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from pipeline.config import LLMConfig, RetryConfig
from pipeline.contract import Artifact, StageContext
from pipeline.editplan import load_plan, save_plan
from pipeline.errors import InputError, StageError
from pipeline.exporters.base import ExportResult
from pipeline.exporters.capcut import CapcutExporter
from pipeline.exporters.edl import EdlExporter
from pipeline.exporters.fcpxml import FcpxmlExporter
from pipeline.exporters.fcpxml_import import parse_project
from pipeline.schemas import validate_behavior
from pipeline.stages.edit import exports as export_stages
from pipeline.util import read_json
from pipeline.workdir import RunDir


def _behavior(overrides: dict | None = None) -> dict:
    value, _ = validate_behavior("edit", overrides or {})
    return value


def _config(behavior: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        kind="edit",
        sha256="sha",
        behavior=behavior or _behavior(),
        behavior_source="inline",
        threads=1,
        llm=LLMConfig(enabled=False),
        retry=RetryConfig(max=1, backoff_sec=0.0),
        export={"target": "capcut"},
    )


def _run(tmp_path) -> RunDir:
    run = RunDir.create(tmp_path / "work", "edit")
    (run.root / "inputs" / "a.mov").write_bytes(b"")
    return run


def _plan() -> dict:
    return {
        "version": 1,
        "source": {"media": ["inputs/a.mov"], "fps": 30, "width": 1080, "height": 1920},
        "tracks": [
            {
                "id": "v1",
                "kind": "video",
                "muted": False,
                "segments": [
                    {
                        "src": "inputs/a.mov",
                        "src_in": 0.0,
                        "src_out": 2.0,
                        "timeline_in": 0.0,
                        "speed": 1.0,
                        "effects": [],
                        "transitions": [],
                    },
                    {
                        "src": "inputs/a.mov",
                        "src_in": 2.0,
                        "src_out": 4.0,
                        "timeline_in": 2.0,
                        "speed": 1.0,
                        "effects": [],
                        "transitions": [],
                    },
                ],
            },
            {
                "id": "t1",
                "kind": "text",
                "muted": False,
                "caption_style": "capcut_text_track",
                "segments": [],
            },
        ],
        "captions": [{"start": 0.5, "end": 1.5, "text": "Привет"}],
        "audio": {"target_lufs": -14, "true_peak_dbtp": -1},
        "meta": {},
    }


def _ctx(run: RunDir, behavior: dict | None = None) -> StageContext:
    return StageContext(
        run=run,
        config=_config(behavior),
        stage_name="test_export",
        kind="edit",
        options={},
    )


def test_edl_text_and_timecodes(tmp_path) -> None:
    run = _run(tmp_path)
    result = EdlExporter().render(_plan(), _ctx(run), options={})
    path = run.root / result.artifacts[0].path
    text = path.read_text(encoding="utf-8")
    assert f"TITLE: pipeline-{run.run_id}" in text
    assert "FCM: NON-DROP FRAME" in text
    assert "00:00:00:00 00:00:02:00 00:00:00:00 00:00:02:00" in text
    assert "00:00:02:00 00:00:04:00 00:00:02:00 00:00:04:00" in text
    assert "* FROM CLIP NAME: a.mov" in text
    assert result.metrics["events"] == 2
    assert result.artifacts[0].role == "edl"
    assert path.suffix == ".edl"


def test_fcpxml_structure(tmp_path) -> None:
    run = _run(tmp_path)
    result = FcpxmlExporter().render(_plan(), _ctx(run), options={})
    path = run.root / result.artifacts[0].path
    root = ET.parse(path).getroot()
    assert root.tag == "fcpxml"
    assert root.attrib["version"] == "1.9"
    resources = root.find("resources")
    assert resources is not None
    assert len(resources.findall("format")) == 1
    assets = resources.findall("asset")
    assert len(assets) == 1
    assert assets[0].find("media-rep").attrib["src"].startswith("file://")
    spine = root.find(".//spine")
    assert spine is not None
    clips = spine.findall("clip")
    assert len(clips) == 2
    assert clips[0].attrib["offset"].endswith("s")
    assert clips[1].attrib["offset"] != clips[0].attrib["offset"]
    assert result.metrics["video_segments"] == 2
    assert result.artifacts[0].role == "fcpxml"


def test_fcpxml_target_warns_for_premiere(tmp_path) -> None:
    run = _run(tmp_path)
    result = FcpxmlExporter().render(_plan(), _ctx(run), options={"fcpxml_target": "premiere"})
    assert any("Premiere" in warning for warning in result.warnings)
    assert "-premiere" in (run.root / result.artifacts[0].path).read_text(encoding="utf-8")


MINIMAL_FCPXML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.9">
  <resources>
    <format id="r1" name="FFVideoFormat1080x1920p30" frameDuration="1/30s"
            width="1080" height="1920"/>
    <asset id="r2" name="a.mov" start="0s" duration="10s" hasVideo="1" hasAudio="1"
           format="r1">
      <media-rep kind="original-media" src="file:///tmp/a.mov"/>
    </asset>
  </resources>
  <library>
    <event name="e">
      <project name="p">
        <sequence format="r1" duration="8s" tcStart="0s" tcFormat="NDF">
          <spine>
            <clip offset="0s" start="1s" duration="2s">
              <video ref="r2" offset="0s" duration="2s"/>
            </clip>
            <clip offset="2s" start="3s" duration="2s">
              <video ref="r2" offset="0s" duration="2s"/>
            </clip>
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
"""


def test_parse_project_minimal_fcpxml(tmp_path) -> None:
    project = tmp_path / "project.fcpxml"
    project.write_text(MINIMAL_FCPXML, encoding="utf-8")
    plan, warnings, metrics = parse_project(project)

    assert plan["version"] == 1
    assert plan["source"]["fps"] == pytest.approx(30.0)
    assert plan["source"]["width"] == 1080
    assert plan["source"]["media"] == ["/tmp/a.mov"]
    tracks = {track["id"]: track for track in plan["tracks"]}
    segments = tracks["v1"]["segments"]
    assert len(segments) == 2
    assert segments[0]["src"] == "/tmp/a.mov"
    assert segments[0]["src_in"] == pytest.approx(1.0)
    assert segments[0]["timeline_in"] == pytest.approx(0.0)
    assert segments[1]["timeline_in"] == pytest.approx(2.0)
    assert metrics["segments"] == 2
    assert metrics["assets"] == 1
    assert warnings == []


def test_parse_project_rejects_garbage(tmp_path) -> None:
    project = tmp_path / "broken.fcpxml"
    project.write_text("<not-fcpxml/>", encoding="utf-8")
    with pytest.raises(InputError, match="fcpxml"):
        parse_project(project)


class _FakeVideoSegment:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class _FakeTextSegment:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class _FakeTrack:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.segments: list[object] = []

    def add_segment(self, segment: object) -> None:
        self.segments.append(segment)


class _FakeDraft:
    def __init__(self, path: str, **kwargs) -> None:
        self.path = path
        self.kwargs = kwargs
        self.tracks: list[_FakeTrack] = []
        self.saved = False

    def add_track(self, track: _FakeTrack) -> None:
        self.tracks.append(track)

    def save(self) -> None:
        self.saved = True


def _real_plan(src: str) -> dict:
    """Plan that fits the 1-second fixture (src_in/src_out <= media duration)."""
    plan = _plan()
    plan["source"]["media"] = [src]
    segments = [
        {
            "src": src,
            "src_in": 0.0,
            "src_out": 0.4,
            "timeline_in": 0.0,
            "speed": 1.0,
            "effects": [],
            "transitions": [],
        },
        {
            "src": src,
            "src_in": 0.4,
            "src_out": 0.9,
            "timeline_in": 0.4,
            "speed": 1.0,
            "effects": [],
            "transitions": [],
        },
    ]
    plan["tracks"][0]["segments"] = segments
    plan["captions"] = [{"start": 0.2, "end": 0.8, "text": "Привет"}]
    return plan


def test_capcut_exporter_requires_pycapcut(tmp_path, monkeypatch) -> None:
    run = _run(tmp_path)
    monkeypatch.setitem(sys.modules, "pycapcut", None)
    with pytest.raises(StageError, match="pycapcut"):
        CapcutExporter().render(_plan(), _ctx(run), options={})


@pytest.mark.skipif(
    importlib.util.find_spec("pycapcut") is None, reason="pycapcut не установлен в окружении"
)
def test_capcut_exporter_builds_real_draft(tmp_path, media_file) -> None:
    """Integration: the adapter runs against the real pycapcut 0.0.4 API."""
    run = RunDir.create(tmp_path / "work", "edit")
    mapping = run.link_inputs([media_file])
    src = mapping[0]["path"]
    plan = _real_plan(src)
    draft_dir = tmp_path / "drafts"
    behavior = _behavior({"export": {"capcut": {"draft_dir": str(draft_dir)}}})

    result = CapcutExporter().render(plan, _ctx(run, behavior), options={})

    project_dir = draft_dir / f"pipeline-{run.run_id}"
    content = project_dir / "draft_content.json"
    assert content.is_file(), "pycapcut не создал draft_content.json"
    assert (project_dir / "draft_meta_info.json").is_file()
    draft = read_json(content)
    assert len(draft.get("tracks") or []) >= 2
    assert len(draft.get("materials") or {}) >= 1
    pointer = read_json(run.root / result.artifacts[0].path)
    assert pointer["tracks"] >= 2
    assert pointer["segments"] >= 2
    assert result.metrics["text_segments"] == 1
    assert result.engine["name"] == "pycapcut"


@pytest.mark.skipif(
    importlib.util.find_spec("pycapcut") is None, reason="pycapcut не установлен в окружении"
)
def test_capcut_unknown_profile_warns(tmp_path, media_file) -> None:
    run = RunDir.create(tmp_path / "work", "edit")
    mapping = run.link_inputs([media_file])
    behavior = _behavior({"export": {"capcut": {"draft_dir": str(tmp_path / "drafts")}}})
    result = CapcutExporter().render(
        _real_plan(mapping[0]["path"]), _ctx(run, behavior), options={"capcut_version": "auto"}
    )
    assert any("ручная проверка" in warning for warning in result.warnings)


def test_export_stage_wrapper_delegates_to_exporter(tmp_path, monkeypatch) -> None:
    run = _run(tmp_path)
    save_plan(run.root / "edit" / "edit_plan.json", _plan())
    ctx = _ctx(run)

    class _FakeExporter:
        def render(self, plan, ctx, *, options):  # noqa: ARG002
            return ExportResult(
                artifacts=[Artifact("export/x.edl", "edl")],
                warnings=["предупреждение"],
                metrics={"events": 5},
                engine={"name": "fake", "version": "1"},
            )

    monkeypatch.setattr(export_stages, "get_exporter", lambda name: _FakeExporter())
    report = export_stages.ExportEdl().run(ctx)
    assert report.metrics == {"events": 5}
    assert report.warnings == ["предупреждение"]
    assert report.artifacts[0].role == "edl"
    assert report.engine["name"] == "fake"


def test_export_stage_requires_plan(tmp_path) -> None:
    run = _run(tmp_path)
    with pytest.raises(StageError, match="edit_plan"):
        export_stages.ExportFcpxml().run(_ctx(run))


def test_export_wrappers_are_shared_stages() -> None:
    assert export_stages.ExportCapcut.kind is None
    assert export_stages.ExportFcpxml.kind is None
    assert export_stages.ExportEdl.kind is None


def test_import_roundtrip_edl(tmp_path) -> None:
    edl = tmp_path / "project.edl"
    edl.write_text(
        "\n".join(
            [
                "TITLE: test",
                "FCM: NON-DROP FRAME",
                "",
                "001  AX       V     C        00:00:00:00 00:00:02:00 00:00:00:00 00:00:02:00",
                "* FROM CLIP NAME: a.mov",
                "",
            ]
        ),
        encoding="utf-8",
    )
    plan, warnings, metrics = parse_project(edl)
    assert plan["tracks"][0]["segments"][0]["src"] == "a.mov"
    assert plan["tracks"][0]["segments"][0]["src_out"] == pytest.approx(2.0)
    assert metrics["segments"] == 1
    assert any("fps" in warning for warning in warnings)


def test_import_keeps_plan_relative_after_relocate(tmp_path) -> None:
    """parse_project output is meant to be relocated by ``pipeline convert``."""
    project = tmp_path / "project.fcpxml"
    project.write_text(MINIMAL_FCPXML, encoding="utf-8")
    plan, _, _ = parse_project(project)
    original = plan["source"]["media"][0]
    plan["source"]["media"] = ["inputs/a.mov"]
    plan["tracks"][0]["segments"][0]["src"] = "inputs/a.mov"
    plan["tracks"][0]["segments"][1]["src"] = "inputs/a.mov"
    save_plan(tmp_path / "plan.json", plan)
    assert load_plan(tmp_path / "plan.json")["source"]["media"] == ["inputs/a.mov"]
    assert original.startswith("/")


def test_capcut_draft_dir_env_override(tmp_path, monkeypatch) -> None:
    from pipeline.exporters.capcut import DEFAULT_DRAFT_DIR, _draft_dir

    monkeypatch.setenv("CAPCUT_DRAFT_DIR", str(tmp_path / "env-drafts"))
    assert _draft_dir({}) == (tmp_path / "env-drafts").resolve()
    assert _draft_dir({"draft_dir": DEFAULT_DRAFT_DIR}) == (tmp_path / "env-drafts").resolve()
    explicit = tmp_path / "explicit"
    assert _draft_dir({"draft_dir": str(explicit)}) == explicit
