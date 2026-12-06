"""``eye_line`` stage: one-face detection around splice points.

Cut points come from ``edit/segments.json`` (``duplicate_pick``) when present,
otherwise from ``transcript/transcript.json`` boundaries. Frames are extracted
with ffmpeg; MediaPipe is preferred, OpenCV Haar is the fallback, and when
neither is installed the stage reports ``method: "unavailable"`` and degrades to
an empty cut list instead of failing the run. No network calls are made.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import statistics
from pathlib import Path
from typing import Any

from pipeline.contract import STATUS_SKIP, Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.ffmpeg import probe
from pipeline.media.process import require_binary, run_cmd
from pipeline.registry import register
from pipeline.stages.common.ingest import first_video_file
from pipeline.util import atomic_write_json, read_json

OUTPUT_NAME = "eye_line.json"
FRAME_DIR = "render/eye_line"
SAMPLE_WINDOW_SEC = 0.5


@register
class EyeLine(Stage):
    name = "eye_line"
    kind = None
    version = "1"
    requires = ("ingest",)

    def run(self, ctx: StageContext) -> StageReport:
        block = ctx.behavior.get("eye_line") or {}
        if not bool(block.get("enabled", True)):
            ctx.log("выравнивание по линии глаз отключено в конфиге — этап пропущен")
            return ctx.report(status=STATUS_SKIP, metrics={"enabled": False})

        max_shift = float(block.get("max_shift_percent", 25.0))
        samples = int(block.get("sample_frames_per_cut", 3))
        cuts = _cut_points(ctx)
        video = first_video_file(ctx)
        if video is None:
            ctx.warn("видео для детекции лица не найдено — линия глаз не рассчитана")
            return _report(ctx, "unavailable", max_shift, [], 0)

        detector = _build_detector()
        if detector is None:
            ctx.warn("детектор лиц недоступен (нет mediapipe/opencv) — линия глаз не рассчитана")
            return _report(ctx, "unavailable", max_shift, [], 0)

        frames = _extract_frames(ctx, video, cuts, samples)
        result: list[dict[str, Any]] = []
        skipped = 0
        for index, cut in enumerate(cuts):
            time = float(cut["time"])
            centers = _centers_for_cut(detector, frames.get(index, []))
            if not centers:
                skipped += 1
                continue
            before = [value for offset, value in centers if offset < 0]
            after = [value for offset, value in centers if offset >= 0]
            face_center = statistics.median(after or before)
            if before and after:
                shift = abs(statistics.median(after) - statistics.median(before)) * 100.0
            else:
                shift = 0.0
            result.append(
                {
                    "time": round(time, 3),
                    "face_center_x": round(face_center, 4),
                    "shift_percent": round(shift, 2),
                    "risky": shift > max_shift,
                }
            )
        if skipped:
            ctx.warn(f"на {skipped} склейках лицо не найдено — они пропущены")
        if not cuts:
            ctx.warn("точки склейки не найдены — линия глаз не рассчитана")

        risky = sum(1 for cut in result if cut["risky"])
        ctx.log(
            f"линия глаз: склеек {len(result)} из {len(cuts)}, рискованных {risky}, "
            f"метод {detector.method}"
        )
        return _report(ctx, detector.method, max_shift, result, len(cuts), skipped, detector)


def _report(
    ctx: StageContext,
    method: str,
    max_shift: float,
    cuts: list[dict[str, Any]],
    total: int,
    skipped: int = 0,
    detector: _Detector | None = None,
) -> StageReport:
    payload = {
        "enabled": True,
        "method": method,
        "max_shift_percent": max_shift,
        "cuts": cuts,
    }
    path = ctx.ensure_dir("edit") / OUTPUT_NAME
    atomic_write_json(path, payload)
    metrics = {
        "cuts": len(cuts),
        "cut_points": total,
        "risky": sum(1 for cut in cuts if cut["risky"]),
        "skipped": skipped,
        "method": method,
    }
    engine = {"name": method}
    if detector is not None and detector.version:
        engine["version"] = detector.version
    return ctx.report(
        artifacts=[ctx.artifact(path, "eye_line", method=method)],
        metrics=metrics,
        engine=engine,
    )


# -- cut points --------------------------------------------------------------


def _cut_points(ctx: StageContext) -> list[dict[str, Any]]:
    segments = _selected_segments(ctx)
    if segments:
        return _cuts_from_segments(segments)
    return _cuts_from_transcript(ctx)


def _selected_segments(ctx: StageContext) -> list[dict[str, Any]]:
    path = ctx.path("edit", "segments.json")
    if not path.is_file():
        return []
    try:
        payload = read_json(path)
    except (OSError, ValueError):
        return []
    items = payload.get("segments") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and bool(item.get("selected", True))]


def _cuts_from_segments(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(
        (item for item in segments if "src_in" in item and "src_out" in item),
        key=lambda item: (str(item.get("src") or ""), float(item["src_in"])),
    )
    cuts: list[dict[str, Any]] = []
    seen: set[tuple[str, float]] = set()
    for previous, current in zip(ordered, ordered[1:], strict=False):
        boundary = float(current["src_in"])
        source = str(current.get("src") or previous.get("src") or "")
        if (source, boundary) in seen:
            continue
        seen.add((source, boundary))
        cuts.append(
            {
                "time": round(boundary, 3),
                "from": float(previous["src_out"]),
                "to": float(current["src_in"]),
                "src": source,
            }
        )
    return cuts


def _cuts_from_transcript(ctx: StageContext) -> list[dict[str, Any]]:
    path = ctx.path("transcript", "transcript.json")
    if not path.is_file():
        try:
            path = ctx.upstream_artifact("transcribe", "transcript")
        except StageError:
            return []
    try:
        payload = read_json(path)
    except (OSError, ValueError):
        return []
    items = payload.get("segments") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    starts = sorted(
        float(item["start"]) for item in items if isinstance(item, dict) and "start" in item
    )
    cuts: list[dict[str, float]] = []
    seen: set[float] = set()
    for start in starts[1:]:
        if start in seen:
            continue
        seen.add(start)
        cuts.append({"time": round(start, 3), "from": round(start, 3), "to": round(start, 3)})
    return cuts


# -- frames and detection ----------------------------------------------------


def _extract_frames(
    ctx: StageContext,
    default_video: Path,
    cuts: list[dict[str, Any]],
    samples: int,
) -> dict[int, list[tuple[float, Path]]]:
    if not cuts:
        return {}
    ffmpeg = require_binary("ffmpeg", hint="brew install ffmpeg")
    frames_dir = ctx.ensure_dir(*FRAME_DIR.split("/"))
    result: dict[int, list[tuple[float, Path]]] = {}
    durations: dict[str, float] = {}
    for index, cut in enumerate(cuts):
        time = float(cut["time"])
        video = _video_for_cut(ctx, cut, default_video)
        key = str(video)
        if key not in durations:
            durations[key] = _duration(video)
        duration = durations[key]
        offsets = _offsets(samples, duration)
        samples_list: list[tuple[float, Path]] = []
        for position, offset in enumerate(offsets):
            timestamp = min(max(0.0, time + offset), max(0.0, duration - 0.001))
            target = frames_dir / f"cut{index:04d}-{position:02d}.png"
            run_cmd(
                [
                    ffmpeg,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{timestamp:.3f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=640:-2",
                    str(target),
                ],
                quiet=True,
            )
            if target.is_file() and target.stat().st_size > 0:
                samples_list.append((offset, target))
        result[index] = samples_list
    return result


def _video_for_cut(ctx: StageContext, cut: dict[str, Any], default: Path) -> Path:
    raw = str(cut.get("src") or "")
    if not raw:
        return default
    candidate = ctx.run.resolve(raw)
    return candidate if candidate.is_file() else default


def _offsets(samples: int, duration: float) -> list[float]:
    count = max(1, samples)
    window = min(SAMPLE_WINDOW_SEC, max(0.05, duration))
    if count == 1:
        return [0.0]
    step = window / (count - 1)
    return [round(-window / 2 + index * step, 3) for index in range(count)]


def _centers_for_cut(
    detector: _Detector, frames: list[tuple[float, Path]]
) -> list[tuple[float, float]]:
    centers: list[tuple[float, float]] = []
    for offset, path in frames:
        values = detector.detect(path)
        if values:
            centers.append((offset, statistics.median(values)))
    return centers


def _duration(video: Path) -> float:
    try:
        return float(probe(video).get("duration_sec") or 0.0)
    except StageError:
        return 0.0


# -- optional detectors ------------------------------------------------------

FACE_MODEL_ENV = "MEDIAPIPE_FACE_MODEL"
FACE_MODEL_DEFAULT = "~/.local/share/mediapipe/blaze_face_short_range.tflite"


def _tasks_model_path() -> Path:
    value = os.environ.get(FACE_MODEL_ENV, "").strip() or FACE_MODEL_DEFAULT
    return Path(os.path.expanduser(os.path.expandvars(value)))


def _make_tasks_detector() -> Any:
    """Build a mediapipe Tasks FaceDetector (mediapipe >= 1.0)."""
    model_path = _tasks_model_path()
    if not model_path.is_file():
        return None
    try:
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision

        options = vision.FaceDetectorOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
            min_detection_confidence=0.5,
        )
        return vision.FaceDetector.create_from_options(options)
    except Exception:  # noqa: BLE001 - optional engine: fall back to Haar
        return None


class _Detector:
    def __init__(self, method: str, cv2: Any, mediapipe: Any = None) -> None:
        self.method = method
        self.version = _version("mediapipe" if method == "mediapipe" else "opencv-python")
        self._cv2 = cv2
        self._mediapipe = mediapipe
        self._face_detection = None
        self._tasks_detector = None
        if mediapipe is not None:
            solutions = getattr(mediapipe, "solutions", None)
            if solutions is not None:
                try:
                    self._face_detection = solutions.face_detection.FaceDetection(
                        model_selection=1, min_detection_confidence=0.5
                    )
                except Exception:  # noqa: BLE001 - optional engine: fall back below
                    self._face_detection = None
            else:
                self._tasks_detector = _make_tasks_detector()
                if self._tasks_detector is None:
                    self.method = "opencv_haar"
        self._cascade = None

    def detect(self, path: Path) -> list[float]:
        try:
            image = self._cv2.imread(str(path))
            if image is None:
                return []
            _, width = image.shape[:2]
            if not width:
                return []
            if self._face_detection is not None:
                return self._detect_mediapipe(image, width)
            if self._tasks_detector is not None:
                return self._detect_tasks(image, width)
            return self._detect_haar(image, width)
        except Exception:  # noqa: BLE001 - optional engine: a bad frame is not fatal
            return []

    def _detect_mediapipe(self, image: Any, width: int) -> list[float]:
        rgb = self._cv2.cvtColor(image, self._cv2.COLOR_BGR2RGB)
        result = self._face_detection.process(rgb)
        centers: list[float] = []
        for detection in result.detections or []:
            box = detection.location_data.relative_bounding_box
            centers.append(float(box.xmin + box.width / 2))
        return centers

    def _detect_tasks(self, image: Any, width: int) -> list[float]:
        """mediapipe >= 1.0 Tasks API: FaceDetector + blaze_face model."""
        import numpy as np

        mediapipe = self._mediapipe
        rgb = self._cv2.cvtColor(image, self._cv2.COLOR_BGR2RGB)
        mp_image = mediapipe.Image(
            image_format=mediapipe.ImageFormat.SRGB, data=np.ascontiguousarray(rgb)
        )
        result = self._tasks_detector.detect(mp_image)
        centers: list[float] = []
        for detection in result.detections or []:
            box = detection.bounding_box
            centers.append((float(box.origin_x) + float(box.width) / 2) / width)
        return centers

    def _detect_haar(self, image: Any, width: int) -> list[float]:
        if self._cascade is None:
            cascade_path = Path(self._cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
            self._cascade = self._cv2.CascadeClassifier(str(cascade_path))
        gray = self._cv2.cvtColor(image, self._cv2.COLOR_BGR2GRAY)
        faces = self._cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5)
        return [float(x + w / 2) / width for (x, _, w, _) in faces]


def _build_detector() -> _Detector | None:
    try:
        cv2 = importlib.import_module("cv2")
    except Exception:  # noqa: BLE001 - optional dependency, any import failure degrades
        return None
    try:
        mediapipe = importlib.import_module("mediapipe")
    except Exception:  # noqa: BLE001 - optional dependency
        mediapipe = None
    if mediapipe is not None:
        if hasattr(mediapipe, "solutions") or _tasks_model_path().is_file():
            detector = _Detector("mediapipe", cv2, mediapipe)
            if detector.method == "mediapipe":
                return detector
    return _Detector("opencv_haar", cv2)


def _version(package: str) -> str | None:
    try:
        return importlib.metadata.version(package)
    except Exception:  # noqa: BLE001 - metadata is informational only
        return None
