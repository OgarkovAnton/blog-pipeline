"""``beat_map`` stage (P1): BPM / beats / downbeats / sections (§6).

Engines, in order of preference from ``beat.engine``: librosa (if importable),
aubio CLI (``aubiotrack``), then a deterministic pure-stdlib fallback: the track
is decoded by ffmpeg to 22.05 kHz mono PCM, an RMS/onset envelope is built in
windows of 1024 samples (hop 256), BPM comes from the autocorrelation of that
envelope refined by inter-onset intervals, beats are placed on the best phase and
downbeats assume 4/4. The fallback always reports ``engine: fallback`` and a
warning, so a run without optional packages still produces a usable beat map.
"""

from __future__ import annotations

import array
import importlib.util
import math
import statistics
import wave
from pathlib import Path
from typing import Any

from pipeline.contract import STATUS_SKIP, Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import require_binary, run_cmd, which
from pipeline.registry import register

ANALYSIS_SR = 22050
WINDOW = 1024
HOP = 256
MIN_BPM = 60.0
MAX_BPM = 180.0
SECTION_BEATS = 16


@register
class BeatMap(Stage):
    name = "beat_map"
    kind = "clip"
    version = "1"
    requires = ("master",)

    def run(self, ctx: StageContext) -> StageReport:
        try:
            source = ctx.upstream_artifact("master", "master")
        except StageError as exc:
            return ctx.report(
                status=STATUS_SKIP,
                metrics={"reason": "no_master"},
                warnings=[f"нет master.wav ({exc}) — карта битов пропущена"],
            )
        if not source.is_file():
            return ctx.report(
                status=STATUS_SKIP,
                metrics={"reason": "no_master"},
                warnings=["master.wav отсутствует — карта битов пропущена"],
            )

        beat_cfg = ctx.behavior.get("beat") or {}
        min_confidence = float(beat_cfg.get("min_confidence", 0.6))
        preferred = str(beat_cfg.get("engine", "librosa"))
        warnings: list[str] = []
        data: dict[str, Any] | None = None
        engine_name = "fallback"
        engine_version = "1"

        for candidate in _engine_order(preferred):
            if candidate == "librosa":
                if importlib.util.find_spec("librosa") is None:
                    continue
                try:
                    data = _analyze_librosa(source)
                    engine_name, engine_version = "librosa", _package_version("librosa")
                    ctx.log("биты: движок librosa")
                    break
                except Exception as exc:  # noqa: BLE001 - optional engine: degrade, don't fail
                    warnings.append(f"librosa не сработала ({type(exc).__name__}: {exc})")
            elif candidate == "aubio":
                if which("aubiotrack") is None:
                    continue
                try:
                    data = _analyze_aubio(source, ctx)
                    engine_name, engine_version = "aubio", "cli"
                    ctx.log("биты: движок aubio (aubiotrack)")
                    break
                except (StageError, ValueError) as exc:
                    warnings.append(f"aubio не сработал ({exc})")

        if data is None:
            require_binary("ffmpeg", hint="brew install ffmpeg")
            data = _analyze_fallback(source, ctx)
            engine_name, engine_version = "fallback", "1"
            warnings.append(
                "librosa/aubio недоступны — биты посчитаны упрощённым fallback "
                "(точность BPM и долей ограничена)"
            )
            ctx.log("биты: fallback (stdlib)")

        duration = float(data.get("duration_sec") or 0.0)
        confidence = float(data.get("confidence") or 0.0)
        sections = data.get("sections") or []
        low_confidence = _low_confidence(sections, confidence, duration, min_confidence)
        if low_confidence and confidence >= min_confidence:
            # Do not claim high confidence for intervals we just flagged as low.
            flagged = sum(max(0.0, end - start) for start, end in low_confidence)
            if duration > 0 and flagged >= duration * 0.5:
                confidence = round(confidence * (1.0 - flagged / duration), 3)
        if confidence < 0.05:
            warnings.append("в миксе почти нет ритмических событий — сетка битов условная")
        if low_confidence:
            warnings.append(
                f"участки с низкой уверенностью битов: {len(low_confidence)} "
                "(склейки в них рискованные)"
            )

        payload = {
            "bpm": round(float(data.get("bpm") or 0.0), 2),
            "beats": [round(float(value), 3) for value in data.get("beats") or []],
            "downbeats": [round(float(value), 3) for value in data.get("downbeats") or []],
            "sections": sections,
            "confidence": round(confidence, 3),
            "engine": engine_name,
            "min_confidence": min_confidence,
            "low_confidence": low_confidence,
            "duration_sec": round(duration, 3),
        }
        output = ctx.ensure_dir("beat") / "beat_map.json"
        output.write_text(
            _dumps(payload),
            encoding="utf-8",
        )
        beats = payload["beats"]
        ctx.log(
            f"карта битов: {payload['bpm']:.1f} BPM, {len(beats)} бит(ов), "
            f"{len(payload['downbeats'])} downbeat(ов), уверенность {confidence:.2f} "
            f"({engine_name})"
        )
        artifact = ctx.artifact(
            output, "beat_map", bpm=payload["bpm"], engine=engine_name, beats=len(beats)
        )
        return ctx.report(
            artifacts=[artifact],
            metrics={
                "bpm": payload["bpm"],
                "beats": len(beats),
                "downbeats": len(payload["downbeats"]),
                "confidence": payload["confidence"],
                "engine": engine_name,
                "low_confidence_sec": round(sum(end - start for start, end in low_confidence), 3),
            },
            engine={"name": engine_name, "version": engine_version},
            warnings=warnings,
        )


def _dumps(payload: dict[str, Any]) -> str:
    import json

    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _engine_order(preferred: str) -> list[str]:
    order = ["librosa", "aubio"] if preferred != "aubio" else ["aubio", "librosa"]
    return [*order, "fallback"]


def _package_version(name: str) -> str:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:  # noqa: BLE001 - metadata is cosmetic
        return "unknown"


def _low_confidence(
    sections: list[dict[str, Any]], confidence: float, duration: float, minimum: float
) -> list[list[float]]:
    intervals: list[list[float]] = []
    for section in sections:
        value = float(section.get("confidence", confidence))
        if value < minimum:
            start = float(section["start"])
            end = float(section["end"])
            if intervals and abs(intervals[-1][1] - start) < 1e-6:
                intervals[-1][1] = end
            else:
                intervals.append([start, end])
    if not intervals and confidence < minimum and duration > 0:
        intervals.append([0.0, round(duration, 3)])
    return intervals


# --- librosa ---------------------------------------------------------------


def _analyze_librosa(path: Path) -> dict[str, Any]:
    import librosa
    import numpy as np

    signal, sr = librosa.load(str(path), sr=ANALYSIS_SR, mono=True)
    duration = float(librosa.get_duration(y=signal, sr=sr))
    onset_env = librosa.onset.onset_strength(y=signal, sr=sr)
    tempo, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env, sr=sr, units="frames", trim=False
    )
    bpm = float(np.atleast_1d(tempo)[0])
    beats = [float(value) for value in librosa.frames_to_time(beat_frames, sr=sr)]
    if not beats:
        beats = _grid(0.0, duration, 60.0 / max(bpm, 60.0))
    downbeats = _librosa_downbeats(signal, sr, beats)
    sections = _sections_from_beats(beats, downbeats, duration)
    confidence = _librosa_confidence(np.asarray(beats), onset_env, sr)
    _section_confidence(sections, beats, onset_env, sr, 512)
    return {
        "bpm": bpm,
        "beats": beats,
        "downbeats": downbeats,
        "sections": sections,
        "confidence": confidence,
        "duration_sec": duration,
    }


def _librosa_downbeats(signal, sr: int, beats: list[float]) -> list[float]:
    import librosa
    import numpy as np

    if len(beats) < 4:
        return list(beats[::4]) or list(beats[:1])
    spectrum = np.abs(librosa.stft(signal, n_fft=1024))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
    bass = spectrum[freqs < 150.0].sum(axis=0)
    frames = librosa.time_to_frames(np.asarray(beats), sr=sr)
    frames = np.clip(frames, 0, max(len(bass) - 1, 0))
    best_phase, best_energy = 0, -1.0
    for phase in range(4):
        selected = frames[phase::4]
        if len(selected) == 0:
            continue
        energy = float(np.mean(bass[selected]))
        if energy > best_energy:
            best_phase, best_energy = phase, energy
    return [beat for position, beat in enumerate(beats) if position % 4 == best_phase]


def _librosa_confidence(beats, onset_env, sr: int) -> float:
    import librosa
    import numpy as np

    if len(beats) == 0:
        return 0.0
    frames = librosa.time_to_frames(beats, sr=sr)
    frames = np.clip(frames, 0, len(onset_env) - 1)
    values = onset_env[frames]
    peak = float(np.percentile(onset_env, 95)) or 1.0
    support = float(np.mean(np.clip(values / peak, 0.0, 1.0)))
    intervals = np.diff(beats)
    regularity = 1.0
    if len(intervals) > 2 and float(np.mean(intervals)) > 0:
        regularity = 1.0 - min(1.0, float(np.std(intervals)) / float(np.mean(intervals)))
    return max(0.0, min(1.0, 0.6 * support + 0.4 * regularity))


def _sections_from_beats(
    beats: list[float],
    downbeats: list[float],
    duration: float,
) -> list[dict[str, Any]]:
    if duration <= 0:
        return []
    bounds: list[float] = [0.0]
    for index in range(SECTION_BEATS, len(beats), SECTION_BEATS):
        bounds.append(round(beats[index], 3))
    bounds.append(round(duration, 3))
    bounds = sorted({value for value in bounds if 0.0 <= value <= duration})
    sections: list[dict[str, Any]] = []
    for index in range(len(bounds) - 1):
        start, end = bounds[index], bounds[index + 1]
        if end - start < 0.05:
            continue
        label = chr(ord("A") + index % 26)
        sections.append({"start": round(start, 3), "end": round(end, 3), "label": label})
    return sections


# --- aubio -----------------------------------------------------------------


def _analyze_aubio(path: Path, ctx: StageContext) -> dict[str, Any]:
    duration = float(_probe_duration(path))
    result = run_cmd(["aubiotrack", "-i", str(path)], check=True, quiet=True, timeout=120)
    beats = sorted(float(line) for line in result.stdout.splitlines() if _is_number(line))
    if not beats:
        raise StageError("aubiotrack не нашёл битов")
    intervals = [b - a for a, b in zip(beats, beats[1:], strict=False) if b - a > 0.05]
    bpm = 60.0 / statistics.median(intervals) if intervals else 120.0
    bpm = _fold_bpm(bpm)
    downbeats = beats[::4]
    sections = _sections_from_beats(beats, downbeats, duration)
    confidence = _regularity_confidence(intervals)
    return {
        "bpm": bpm,
        "beats": beats,
        "downbeats": downbeats,
        "sections": sections,
        "confidence": confidence,
        "duration_sec": duration,
    }


def _is_number(value: str) -> bool:
    try:
        float(value)
    except ValueError:
        return False
    return True


# --- fallback (stdlib only) ------------------------------------------------


def _analyze_fallback(path: Path, ctx: StageContext) -> dict[str, Any]:
    duration = float(_probe_duration(path))
    samples = _decode_mono(ctx, path)
    envelope = _rms_envelope(samples)
    if not envelope:
        raise StageError("не удалось построить огибающую — файл пустой?")
    onset = _onset_envelope(envelope)
    bpm, confidence = _tempo_from_onsets(onset, samples)
    beats = _place_beats(onset, bpm, duration)
    downbeats = beats[::4]
    sections = _sections_from_beats(beats, downbeats, duration)
    _section_confidence(sections, beats, onset, ANALYSIS_SR, HOP)
    return {
        "bpm": bpm,
        "beats": beats,
        "downbeats": downbeats,
        "sections": sections,
        "confidence": confidence,
        "duration_sec": duration,
    }


def _decode_mono(ctx: StageContext, source: Path) -> list[int]:
    target = ctx.ensure_dir("beat") / "_analysis_mono.wav"
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(ANALYSIS_SR),
            "-c:a",
            "pcm_s16le",
            "-fflags",
            "+bitexact",
            str(target),
        ],
        check=True,
        quiet=True,
    )
    with wave.open(str(target), "rb") as handle:
        frames = handle.readframes(handle.getnframes())
    samples = array.array("h")
    samples.frombytes(frames)
    return samples


def _rms_envelope(samples: list[int]) -> list[float]:
    envelope: list[float] = []
    for start in range(0, len(samples) - WINDOW, HOP):
        chunk = samples[start : start + WINDOW]
        total = 0
        for value in chunk:
            total += value * value
        envelope.append(math.sqrt(total / len(chunk)) / 32768.0)
    return envelope


def _onset_envelope(envelope: list[float]) -> list[float]:
    onset = [0.0]
    for index in range(1, len(envelope)):
        onset.append(max(0.0, envelope[index] - envelope[index - 1]))
    peak = max(onset) if onset else 0.0
    if peak <= 1e-9:
        return onset
    return [value / peak for value in onset]


def _tempo_from_onsets(onset: list[float], samples: list[int]) -> tuple[float, float]:
    sr = ANALYSIS_SR
    frames_per_second = sr / HOP
    min_lag = max(1, int(round(60.0 * frames_per_second / MAX_BPM)))
    max_lag = max(min_lag + 1, int(round(60.0 * frames_per_second / MIN_BPM)))
    max_lag = min(max_lag, len(onset) // 2) if len(onset) > 4 else max_lag
    best_lag, best_score = 0, 0.0
    scores: dict[int, float] = {}
    for lag in range(min_lag, max_lag + 1):
        if lag >= len(onset) - 1:
            break
        left = onset[:-lag]
        right = onset[lag:]
        numerator = sum(a * b for a, b in zip(left, right, strict=False))
        norm_left = math.sqrt(sum(a * a for a in left))
        norm_right = math.sqrt(sum(b * b for b in right))
        if norm_left <= 1e-9 or norm_right <= 1e-9:
            continue
        score = numerator / (norm_left * norm_right)
        scores[lag] = score
        if score > best_score:
            best_lag, best_score = lag, score
    if best_lag == 0:
        return 120.0, 0.0

    refined = float(best_lag)
    previous = scores.get(best_lag - 1)
    following = scores.get(best_lag + 1)
    if previous is not None and following is not None:
        denominator = previous - 2 * best_score + following
        if abs(denominator) > 1e-9:
            refined += 0.5 * (previous - following) / denominator
    bpm = 60.0 * sr / (refined * HOP)
    bpm = _fold_bpm(bpm)

    peaks = _onset_peaks(onset)
    if len(peaks) >= 4:
        times = [index * HOP / sr for index in peaks]
        intervals = [b - a for a, b in zip(times, times[1:], strict=False) if 0.2 <= b - a <= 1.5]
        if intervals:
            candidate = 60.0 / statistics.median(intervals)
            candidate = _fold_bpm(candidate)
            if abs(candidate - bpm) / bpm <= 0.2:
                bpm = candidate
                best_score = max(best_score, 0.5 + 0.5 * _regularity_confidence(intervals))
    confidence = max(0.0, min(1.0, (best_score - 0.1) / 0.6))
    return round(bpm, 2), confidence


def _fold_bpm(bpm: float) -> float:
    while bpm > MAX_BPM:
        bpm /= 2.0
    while bpm < MIN_BPM:
        bpm *= 2.0
    return bpm


def _onset_peaks(onset: list[float]) -> list[int]:
    if len(onset) < 3:
        return []
    mean = statistics.fmean(onset)
    deviation = statistics.pstdev(onset)
    threshold = mean + 0.8 * deviation
    peaks: list[int] = []
    for index in range(1, len(onset) - 1):
        value = onset[index]
        if value >= threshold and value >= onset[index - 1] and value > onset[index + 1]:
            if peaks and index - peaks[-1] < max(2, int(0.15 * ANALYSIS_SR / HOP)):
                continue
            peaks.append(index)
    return peaks


def _regularity_confidence(intervals: list[float]) -> float:
    if len(intervals) < 2:
        return 0.4
    mean = statistics.fmean(intervals)
    if mean <= 0:
        return 0.0
    deviation = statistics.pstdev(intervals)
    return max(0.0, min(1.0, 1.0 - deviation / mean))


def _local_peak(values: list[float], index: int, radius: int = 3) -> float:
    if values is None or len(values) == 0 or index < 0 or index >= len(values):
        return 0.0
    start = max(0, index - radius)
    end = min(len(values), index + radius + 1)
    return float(max(values[start:end]))


def _place_beats(onset: list[float], bpm: float, duration: float) -> list[float]:
    if bpm <= 0 or duration <= 0:
        return []
    period = 60.0 / bpm
    steps = max(1, int(round(duration / period)))
    best_offset, best_score = 0.0, -1.0
    for candidate in range(24):
        offset = period * candidate / 24.0
        score = 0.0
        for index in range(steps):
            time = offset + index * period
            if time > duration:
                break
            frame = int(time * ANALYSIS_SR / HOP)
            score += _local_peak(onset, frame)
        if score > best_score:
            best_offset, best_score = offset, score
    beats: list[float] = []
    index = 0
    while True:
        time = best_offset + index * period
        if time > duration + 1e-6:
            break
        beats.append(round(time, 3))
        index += 1
    return beats


def _section_confidence(
    sections: list[dict[str, Any]],
    beats: list[float],
    onset: list[float],
    sr: int,
    hop: int,
) -> None:
    peak = float(max(onset)) if len(onset) else 0.0
    for section in sections:
        values = []
        for beat in beats:
            if section["start"] <= beat < section["end"]:
                frame = int(beat * sr / hop)
                values.append(_local_peak(onset, frame))
        support = (sum(values) / len(values) / peak) if values and peak > 0 else 0.0
        section["confidence"] = round(max(0.0, min(1.0, support)), 3)


def _probe_duration(path: Path) -> float:
    from pipeline.stages.clip.audio_analyze import probe_media

    return float(probe_media(path).get("duration_sec") or 0.0)


def _grid(offset: float, duration: float, period: float) -> list[float]:
    beats: list[float] = []
    index = 0
    while offset + index * period <= duration + 1e-6:
        beats.append(round(offset + index * period, 3))
        index += 1
    return beats
