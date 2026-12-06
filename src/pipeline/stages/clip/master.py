"""``master`` stage (P1): two-pass EBU R128 normalisation → ``mix/master.wav`` (§5).

The first pass measures integrated loudness / true peak / LRA / threshold, the
second applies ``loudnorm`` with those measurements to reach
``mix.master.target_lufs`` / ``true_peak_dbtp``. The result is re-measured and
the stage warns when it drifts more than 1 LU or 0.5 dBTP from the target.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import engine_info, require_binary, run_cmd
from pipeline.registry import register
from pipeline.stages.clip.audio_analyze import SILENCE_LUFS, measure_loudness, probe_media

SAMPLE_RATE = 48000
LU_TOLERANCE = 1.0
TP_TOLERANCE = 0.5


@register
class Master(Stage):
    name = "master"
    kind = "clip"
    version = "1"
    requires = ("mix",)

    def run(self, ctx: StageContext) -> StageReport:
        require_binary("ffmpeg", hint="brew install ffmpeg")
        source = ctx.upstream_artifact("mix", "mix")
        if not source.is_file():
            raise StageError(f"mix.wav не найден: {ctx.rel(source)}")

        master_cfg = (ctx.behavior.get("mix") or {}).get("master") or {}
        target_lufs = float(master_cfg.get("target_lufs", -14.0))
        target_tp = float(master_cfg.get("true_peak_dbtp", -1.0))

        measured = measure_loudness(source)
        lufs_in = measured.get("input_i")
        output = ctx.ensure_dir("mix") / "master.wav"
        warnings: list[str] = []

        if lufs_in is None or lufs_in <= SILENCE_LUFS:
            warnings.append("mix.wav слишком тихий/пустой для loudnorm — копия без нормализации")
            run_cmd(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(source)]
                + _encode_args(output),
                check=True,
                log=ctx.log,
            )
        else:
            filter_spec = _two_pass_filter(target_lufs, target_tp, measured)
            ctx.log(
                f"loudnorm: вход {lufs_in:.2f} LUFS / {measured.get('input_tp')} dBTP "
                f"→ цель {target_lufs:.1f} LUFS / {target_tp:.1f} dBTP"
            )
            run_cmd(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(source)]
                + ["-af", filter_spec]
                + _encode_args(output),
                check=True,
                log=ctx.log,
            )

        final = measure_loudness(output)
        lufs_out = final.get("input_i")
        peak_out = final.get("input_tp")
        if lufs_out is None:
            warnings.append("замер мастера не удался — уровень не подтверждён")
        else:
            if abs(float(lufs_out) - target_lufs) > LU_TOLERANCE:
                warnings.append(
                    f"мастер {lufs_out:.2f} LUFS: отклонение от цели "
                    f"{target_lufs:.1f} LUFS больше {LU_TOLERANCE:g} LU"
                )
        if peak_out is not None and float(peak_out) > target_tp + TP_TOLERANCE:
            warnings.append(
                f"true peak {peak_out:.2f} dBTP выше цели {target_tp:.1f} на "
                f"больше {TP_TOLERANCE:g} dB"
            )
        if peak_out is not None and float(peak_out) > 0:
            warnings.append("клиппинг: true peak выше 0 dBTP")

        duration = float(probe_media(output).get("duration_sec") or 0.0)
        ctx.log(
            f"мастер готов: {ctx.rel(output)} — {lufs_out} LUFS, {peak_out} dBTP, {duration:.2f} с"
        )
        return ctx.report(
            artifacts=[ctx.artifact(output, "master", duration_sec=round(duration, 3))],
            metrics={
                "lufs_in": lufs_in,
                "lufs_out": lufs_out,
                "true_peak_dbtp": peak_out,
                "target_lufs": target_lufs,
                "target_true_peak_dbtp": target_tp,
                "duration_sec": round(duration, 3),
            },
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
            warnings=warnings,
        )


def _two_pass_filter(target_lufs: float, target_tp: float, measured: dict[str, Any]) -> str:
    parts = [
        f"I={target_lufs:.2f}",
        f"TP={target_tp:.2f}",
        "LRA=11",
        f"measured_I={float(measured['input_i']):.2f}",
    ]
    if measured.get("input_tp") is not None:
        parts.append(f"measured_TP={float(measured['input_tp']):.2f}")
    if measured.get("input_lra") is not None:
        parts.append(f"measured_LRA={float(measured['input_lra']):.2f}")
    if measured.get("input_thresh") is not None:
        parts.append(f"measured_thresh={float(measured['input_thresh']):.2f}")
    parts.extend(["offset=0", "linear=false", "print_format=summary"])
    return "loudnorm=" + ":".join(parts)


def _encode_args(output: Path) -> list[str]:
    return [
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        "2",
        "-c:a",
        "pcm_s24le",
        "-fflags",
        "+bitexact",
        str(output),
    ]
