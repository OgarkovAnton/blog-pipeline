"""``tts`` stage: script.json → tts/voice.wav 48 kHz / 24 bit (ai-avatar.md §5).

One adapter, the engine is chosen by ``TTS_ENGINE`` (env wins) or
``ctx.behavior["tts"]["engine"]``:

- ``piper`` — CLI, per-sentence synthesis, pauses via ffmpeg ``apad``, concat;
- ``silero`` / ``xtts`` — python-package stub, called only when importable;
- any missing engine/model degrades to ffmpeg silence of the estimated duration,
  so the pipeline still reaches the export with a warning (exit 3).
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import engine_info, require_binary, run_cmd, which
from pipeline.registry import register
from pipeline.stages.avatar.script import estimate_duration, load_script
from pipeline.util import expand_path

DEGRADED_WARNING = "TTS-движок не установлен: сгенерирована тишина (заглушка)"
VOICE_DIR = ("tts",)
VOICE_NAME = "voice.wav"
DEFAULT_SAMPLE_RATE = 48000
DEFAULT_VOICE = "ru_RU-irina-medium"


@register
class Tts(Stage):
    name = "tts"
    kind = "avatar"
    version = "1"
    requires = ("script",)

    def cache_material(self, ctx: StageContext) -> dict[str, Any]:
        material = super().cache_material(ctx)
        material["engine_env"] = ctx.env("TTS_ENGINE")
        material["voice_path_env"] = ctx.env("TTS_VOICE_PATH")
        material["voice_config_env"] = ctx.env("TTS_VOICE_CONFIG")
        return material

    def run(self, ctx: StageContext) -> StageReport:
        behavior = dict(ctx.behavior.get("tts") or {})
        script_path = ctx.upstream_artifact("script", "script")
        script = load_script(script_path)
        sentences: list[dict[str, Any]] = list(script.get("sentences") or [])
        if not sentences:
            raise StageError("tts: script.json не содержит предложений")

        engine = str(ctx.env("TTS_ENGINE") or behavior.get("engine") or "piper")
        voice = str(behavior.get("voice") or DEFAULT_VOICE)
        speed = float(behavior.get("speed", 1.0))
        sample_rate = int(behavior.get("sample_rate", DEFAULT_SAMPLE_RATE))
        estimate = float(script.get("duration_estimate_sec") or estimate_duration(sentences))
        output_path = ctx.ensure_dir(*VOICE_DIR) / VOICE_NAME

        degraded = False
        reason = ""
        engine_payload: dict[str, Any] = {"name": engine, "version": "stub"}
        if engine == "piper":
            prepared = _piper_voice(voice)
            binary = which("piper")
            if prepared is None or binary is None:
                reason = _missing_reason(engine, voice, binary, prepared)
                degraded = True
            else:
                model_path, config_path = prepared
                try:
                    _synthesize_piper(
                        ctx,
                        binary=binary,
                        model_path=model_path,
                        config_path=config_path,
                        sentences=sentences,
                        output_path=output_path,
                        speed=speed,
                    )
                    engine_payload = _piper_engine_info(binary)
                except StageError as exc:
                    reason = f"piper: {exc}"
                    degraded = True
        elif engine in ("silero", "xtts"):
            if not _python_engine_available(engine):
                reason = f"python-пакет движка «{engine}» не установлен"
                degraded = True
            else:
                try:
                    _synthesize_python_engine(
                        ctx,
                        engine=engine,
                        sentences=sentences,
                        output_path=output_path,
                        speed=speed,
                    )
                    engine_payload = {"name": engine, "version": "python"}
                except StageError as exc:
                    reason = f"{engine}: {exc}"
                    degraded = True
        else:
            reason = f"неизвестный TTS-движок «{engine}»"
            degraded = True

        if degraded:
            ctx.log(f"tts: деградация — {reason}")
            ctx.warn(DEGRADED_WARNING)
            duration = estimate if estimate > 0 else estimate_duration(sentences)
            if duration <= 0:
                raise StageError("tts: не удалось оценить длительность тишины")
            _write_silence(ctx, output_path, duration)
            engine_payload = {"name": engine, "version": "degraded"}

        duration = probe_duration(output_path)
        if duration <= 0:
            raise StageError(f"tts: voice.wav пустой или без длительности: {output_path}")

        ctx.log(
            f"tts: {engine}, {duration:.2f} с, "
            f"{'заглушка' if degraded else 'синтез'}, {len(sentences)} предложений"
        )
        return ctx.report(
            artifacts=[
                ctx.artifact(
                    output_path,
                    "voice",
                    sample_rate=sample_rate,
                    channels=1,
                    bits=24,
                    degraded=degraded,
                )
            ],
            metrics={
                "engine": engine,
                "duration_sec": duration,
                "sentences": len(sentences),
                "degraded": degraded,
                "sample_rate": sample_rate,
                "speed": speed,
            },
            engine=engine_payload,
        )


# --- engine discovery -------------------------------------------------------


def _piper_voice(voice: str) -> tuple[Path, Path] | None:
    """Return (model.onnx, config.json) when both exist."""
    env_path = os.environ.get("TTS_VOICE_PATH", "").strip()
    if env_path:
        model_path = expand_path(env_path)
    else:
        model_path = expand_path(f"~/.local/share/piper/{voice}.onnx")
    if not model_path.is_file():
        return None
    config_env = os.environ.get("TTS_VOICE_CONFIG", "").strip()
    if config_env:
        config_path = expand_path(config_env)
    else:
        # piper voices ship as ``voice.onnx`` + ``voice.onnx.json``; older
        # distributions used ``voice.json`` next to the model.
        candidates = [
            model_path.with_name(model_path.name + ".json"),
            model_path.with_suffix(".json"),
        ]
        config_path = next((path for path in candidates if path.is_file()), candidates[0])
    if not config_path.is_file():
        return None
    return model_path, config_path


def _piper_engine_info(binary: str) -> dict[str, Any]:
    """``{"name": "piper", "version": ...}``; older piper has no ``--version``."""
    info = engine_info("piper", [binary, "--version"])
    version = str(info.get("version") or "").strip()
    if not version or version.lower().startswith(("usage", "error")) or len(version) > 60:
        info["version"] = "unknown"
    return info


def _missing_reason(
    engine: str, voice: str, binary: str | None, prepared: tuple[Path, Path] | None
) -> str:
    if binary is None:
        return f"бинарь «{engine}» не найден в PATH"
    if prepared is None:
        return f"голос «{voice}» не найден (TTS_VOICE_PATH или ~/.local/share/piper/{voice}.onnx)"
    return "движок недоступен"


def _python_engine_available(engine: str) -> bool:
    module = {"xtts": "TTS", "silero": "silero"}.get(engine, engine)
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


# --- piper ------------------------------------------------------------------


def _synthesize_piper(
    ctx: StageContext,
    *,
    binary: str,
    model_path: Path,
    config_path: Path,
    sentences: list[dict[str, Any]],
    output_path: Path,
    speed: float,
) -> None:
    """Synthesize each sentence, pad by its pause, concatenate to one wav."""
    require_binary("ffmpeg", hint="brew install ffmpeg")
    parts_dir = ctx.ensure_dir("tts", "parts")
    length_scale = 1.0 / speed if speed > 0 else 1.0
    parts: list[Path] = []
    pauses: list[float] = []
    for index, sentence in enumerate(sentences):
        text = str(sentence.get("text") or "").strip()
        if not text:
            continue
        part_path = parts_dir / f"part-{index:03d}.wav"
        argv = [
            binary,
            "--model",
            str(model_path),
            "--config",
            str(config_path),
            "--output_file",
            str(part_path),
        ]
        if abs(speed - 1.0) > 1e-3:
            # piper-tts (pip) spells the duration multiplier ``--length-scale``.
            argv.extend(["--length-scale", f"{length_scale:.4f}"])
        # VITS sampling is stochastic by default; zero noise keeps reruns
        # byte-identical (shared.md §5: same input must not change artifacts).
        argv.extend(["--noise-scale", "0.0", "--noise-w-scale", "0.0"])
        run_cmd(argv, stdin_text=text + "\n", log=ctx.log)
        if not part_path.is_file() or part_path.stat().st_size == 0:
            raise StageError(f"piper не создал аудио для предложения {index}")
        parts.append(part_path)
        pauses.append(max(0.0, float(sentence.get("pause_after_ms", 0)) / 1000.0))
    if not parts:
        raise StageError("piper: нет текста для синтеза")

    command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for part in parts:
        command.extend(["-i", str(part)])
    filters: list[str] = []
    labels: list[str] = []
    for index, pause in enumerate(pauses):
        label = f"p{index}"
        filters.append(
            f"[{index}:a]aresample={DEFAULT_SAMPLE_RATE},"
            "aformat=sample_fmts=s32:sample_rates=48000:channel_layouts=mono,"
            f"apad=pad_dur={pause:.3f}[{label}]"
        )
        labels.append(f"[{label}]")
    if len(labels) == 1:
        filters.append(f"{labels[0]}anull[out]")
    else:
        filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[out]")
    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[out]",
            "-c:a",
            "pcm_s24le",
            "-ar",
            str(DEFAULT_SAMPLE_RATE),
            "-ac",
            "1",
            str(output_path),
        ]
    )
    run_cmd(command, log=ctx.log)


# --- python engines (bake-off stubs) ---------------------------------------


def _synthesize_python_engine(
    ctx: StageContext,
    *,
    engine: str,
    sentences: list[dict[str, Any]],
    output_path: Path,
    speed: float,
) -> None:
    """Call a python TTS package when installed; raise StageError otherwise.

    Both engines are bake-off candidates: their exact APIs are pinned by the
    package version, so the adapter only covers the documented entry points and
    degrades (silence) on any mismatch instead of failing the pipeline.
    """
    text = " ".join(str(sentence.get("text") or "").strip() for sentence in sentences).strip()
    if not text:
        raise StageError("нет текста для синтеза")
    raw_path = output_path.with_name("voice.raw.wav")
    if engine == "xtts":
        try:
            from TTS.api import TTS  # type: ignore[import-not-found]
        except ImportError as exc:
            raise StageError("python-пакет Coqui TTS (xtts) не установлен") from exc
        try:
            model = TTS(model_name="tts_models/multilingual/multi-dataset/xtts_v2")
            model.tts_to_file(text=text, language="ru", file_path=str(raw_path), speed=speed)
        except Exception as exc:  # noqa: BLE001 - engine errors degrade, never crash
            raise StageError(f"xtts не смог синтезировать речь: {exc}") from exc
    elif engine == "silero":
        try:
            import silero  # type: ignore[import-not-found]
        except ImportError as exc:
            raise StageError("python-пакет silero не установлен") from exc
        synth = getattr(silero, "synthesize", None)
        if not callable(synth):
            raise StageError("модуль silero не предоставляет synthesize()")
        try:
            synth(text, str(raw_path), sample_rate=DEFAULT_SAMPLE_RATE)
        except Exception as exc:  # noqa: BLE001 - engine errors degrade, never crash
            raise StageError(f"silero не смог синтезировать речь: {exc}") from exc
    else:  # pragma: no cover - guarded by the caller
        raise StageError(f"неизвестный TTS-движок «{engine}»")
    if not raw_path.is_file() or raw_path.stat().st_size == 0:
        raise StageError(f"{engine} не создал аудио")
    _convert_voice(ctx, raw_path, output_path)
    raw_path.unlink(missing_ok=True)


def _convert_voice(ctx: StageContext, source: Path, target: Path) -> None:
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-ac",
            "1",
            "-ar",
            str(DEFAULT_SAMPLE_RATE),
            "-c:a",
            "pcm_s24le",
            str(target),
        ],
        log=ctx.log,
    )


# --- degradation and probes -------------------------------------------------


def _write_silence(ctx: StageContext, output_path: Path, duration: float) -> None:
    require_binary("ffmpeg", hint="brew install ffmpeg")
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r={DEFAULT_SAMPLE_RATE}:cl=mono",
            "-t",
            f"{max(duration, 0.1):.3f}",
            "-c:a",
            "pcm_s24le",
            "-ar",
            str(DEFAULT_SAMPLE_RATE),
            "-ac",
            "1",
            str(output_path),
        ],
        log=ctx.log,
    )


def probe_duration(path: Path | str) -> float:
    """ffprobe duration in seconds (0.0 when unknown)."""
    require_binary("ffprobe", hint="brew install ffmpeg")
    result = run_cmd(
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
        quiet=True,
        check=False,
    )
    if not result.ok:
        return 0.0
    try:
        return round(float(result.stdout.strip()), 3)
    except ValueError:
        return 0.0


__all__ = ["DEGRADED_WARNING", "Tts", "probe_duration"]
