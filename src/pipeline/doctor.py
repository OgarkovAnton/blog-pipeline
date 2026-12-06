"""``pipeline doctor``: environment checks (spec: environment.md §3).

Exit code: 0 — нет ошибок (предупреждения допустимы), 3 — есть провалы.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pipeline.errors import EXIT_OK, EXIT_PARTIAL

Echo = Callable[[str], None]
REQUIRED_FILTERS = ("loudnorm", "sidechaincompress", "acrossfade", "silencedetect")


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str
    hint: str = ""


@dataclass
class DoctorReport:
    checks: list[Check] = field(default_factory=list)

    @property
    def failures(self) -> list[Check]:
        return [check for check in self.checks if check.status == "fail"]

    @property
    def warnings(self) -> list[Check]:
        return [check for check in self.checks if check.status == "warn"]

    def to_dict(self) -> dict:
        return {
            "status": "ok" if not self.failures else "failed",
            "checks": [
                {"name": c.name, "status": c.status, "detail": c.detail, "hint": c.hint}
                for c in self.checks
            ],
            "failures": len(self.failures),
            "warnings": len(self.warnings),
        }


def run_doctor(*, as_json: bool = False, echo: Echo = print) -> int:
    report = collect_checks()
    if as_json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_human(report, echo)
    return EXIT_OK if not report.failures else EXIT_PARTIAL


def collect_checks() -> DoctorReport:
    report = DoctorReport()
    report.checks.append(_python_check())
    report.checks.extend(_media_checks())
    report.checks.extend(_whisper_checks())
    report.checks.extend(_capcut_checks())
    report.checks.extend(_python_package_checks())
    report.checks.extend(_env_checks())
    report.checks.extend(_stage_graph_checks())
    return report


# -- individual checks -------------------------------------------------------


def _python_check() -> Check:
    version = ".".join(str(part) for part in sys.version_info[:3])
    return Check("python", "ok", f"Python {version} ({sys.executable})")


def _media_checks() -> list[Check]:
    checks: list[Check] = []
    for binary in ("ffmpeg", "ffprobe"):
        path = shutil.which(binary)
        if not path:
            checks.append(Check(binary, "fail", "не найден", "brew install ffmpeg"))
            continue
        version = _command_version([binary, "-version"])
        checks.append(Check(binary, "ok", f"{version} ({path})"))
    if shutil.which("ffmpeg"):
        try:
            output = subprocess.run(  # noqa: S603 - fixed binary, no user input
                ["ffmpeg", "-hide_banner", "-filters"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            output = ""
        missing = [name for name in REQUIRED_FILTERS if name not in output]
        if missing:
            checks.append(
                Check(
                    "ffmpeg-фильтры",
                    "fail",
                    f"нет фильтров: {', '.join(missing)}",
                    "переустановите ffmpeg с полным набором фильтров",
                )
            )
        else:
            checks.append(Check("ffmpeg-фильтры", "ok", ", ".join(REQUIRED_FILTERS)))
    return checks


def _whisper_checks() -> list[Check]:
    checks: list[Check] = []
    path = shutil.which("whisper-cli")
    checks.append(
        Check(
            "whisper-cli", "ok" if path else "warn", path or "не найден", "brew install whisper-cpp"
        )
    )
    model = os.environ.get("MAKEMYCLIP_WHISPER_MODEL", "").strip()
    if not model:
        checks.append(
            Check(
                "whisper-модель",
                "warn",
                "MAKEMYCLIP_WHISPER_MODEL не задан — транскрипция будет пропущена",
                "export MAKEMYCLIP_WHISPER_MODEL=~/.cache/whisper/ggml-large-v3.bin",
            )
        )
    else:
        model_path = Path(os.path.expanduser(os.path.expandvars(model)))
        if not model_path.is_file():
            checks.append(
                Check(
                    "whisper-модель",
                    "warn",
                    f"файл не найден: {model_path}",
                    "докачайте модель (environment.md §5)",
                )
            )
        else:
            size_gb = model_path.stat().st_size / (1024**3)
            status = "ok" if size_gb >= 2.5 else "warn"
            detail = f"{model_path.name} — {size_gb:.2f} ГБ"
            if size_gb < 3.5:
                smoke = _whisper_smoke(model_path)
                if smoke is not None:
                    status, detail = "warn", f"{detail}; smoke-прогон: {smoke}"
            checks.append(
                Check("whisper-модель", status, detail, "докачайте модель (environment.md §5)")
            )
    return checks


def _whisper_smoke(model_path: Path) -> str | None:
    """Short *speech* sample through whisper-cli: catches broken models/Metal builds.

    A tone is not used on purpose — whisper hallucinates/repeats on silence and a
    smoke check must finish in seconds. Without a TTS voice the smoke is skipped.
    """
    import tempfile

    binary = shutil.which("whisper-cli")
    voice = _russian_voice()
    if binary is None or voice is None:
        return None
    with tempfile.TemporaryDirectory(prefix="pipeline-doctor-") as tmp:
        aiff = Path(tmp) / "smoke.aiff"
        wav = Path(tmp) / "smoke.wav"
        out_base = Path(tmp) / "smoke"
        try:
            say = subprocess.run(  # noqa: S603 - fixed binary
                ["say", "-v", voice, "-o", str(aiff), "Проверка модели."],
                capture_output=True,
                timeout=30,
                check=False,
            )
            if say.returncode != 0 or not aiff.is_file():
                return None
            subprocess.run(  # noqa: S603 - fixed binaries
                [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(aiff),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    str(wav),
                ],
                capture_output=True,
                timeout=30,
                check=True,
            )
            result = subprocess.run(  # noqa: S603
                [
                    binary,
                    "-m",
                    str(model_path),
                    "-f",
                    str(wav),
                    "-oj",
                    "-of",
                    str(out_base),
                    "-l",
                    "ru",
                    "-np",
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return "таймаут smoke-прогона (модель/движок завис)"
        except (OSError, subprocess.SubprocessError) as exc:
            return f"не удалось запустить ({exc})"
        if result.returncode != 0:
            tail = (result.stderr or result.stdout or "").strip().splitlines()[-1:]
            return f"код {result.returncode}: {tail[0][:120] if tail else 'без вывода'}"
    return None


def _russian_voice() -> str | None:
    try:
        result = subprocess.run(  # noqa: S603 - fixed binary
            ["say", "-v", "?"], capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for line in result.stdout.splitlines():
        if "ru_RU" in line:
            return line.split()[0]
    return None


def _capcut_checks() -> list[Check]:
    checks: list[Check] = []
    draft_dir = os.environ.get("CAPCUT_DRAFT_DIR", "").strip() or os.path.expanduser(
        "~/Movies/CapCut/User Data/Projects/com.lveditor.draft"
    )
    draft_path = Path(os.path.expanduser(os.path.expandvars(draft_dir)))
    checks.append(
        Check(
            "CapCut draft dir",
            "ok" if draft_path.is_dir() else "warn",
            str(draft_path),
            "задайте CAPCUT_DRAFT_DIR или установите CapCut desktop",
        )
    )
    clip = shutil.which("clip")
    checks.append(
        Check(
            "makemyclip (clip)",
            "ok" if clip else "warn",
            clip or "не найден",
            "npm install -g @makemyclip/editor",
        )
    )
    return checks


def _python_package_checks() -> list[Check]:
    checks: list[Check] = []
    packages = [
        ("pycapcut", "P0: экспорт CapCut draft"),
        ("draftseam", "P0: fallback/патч draft"),
        ("cv2", "P0: детекция лица (fallback)"),
        ("mediapipe", "P0: линия глаз"),
        ("librosa", "P1: биты/сведение"),
    ]
    for module, purpose in packages:
        found = importlib.util.find_spec(module) is not None
        checks.append(
            Check(
                module,
                "ok" if found else "warn",
                "установлен" if found else f"нет ({purpose})",
                "pip install в .venv (environment.md §2)",
            )
        )
    return checks


def _env_checks() -> list[Check]:
    checks: list[Check] = []
    has_key = bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())
    checks.append(
        Check(
            "DEEPSEEK_API_KEY",
            "ok" if has_key else "warn",
            "задан" if has_key else "не задан — LLM-этапы деградируют (P0 работает без LLM)",
        )
    )
    engine = os.environ.get("TTS_ENGINE", "").strip()
    checks.append(
        Check("TTS_ENGINE", "ok" if engine else "warn", engine or "не задан (нужно для P2)")
    )
    model = os.environ.get("LIPSYNC_MODEL", "").strip()
    if not model:
        checks.append(Check("LIPSYNC_MODEL", "warn", "не задан — lipsync собирает заглушку"))
    else:
        command = os.environ.get("LIPSYNC_CMD", "").strip()
        if command:
            executable = command.split()[0]
            exists = Path(os.path.expanduser(executable)).is_file()
            checks.append(
                Check(
                    "lip-sync",
                    "ok" if exists else "warn",
                    f"{model}: {executable}"
                    if exists
                    else f"{model}: LIPSYNC_CMD не найден ({executable})",
                    "проверьте LIPSYNC_CMD/модель (docs/specs/environment.md §2.3)",
                )
            )
        else:
            found = shutil.which(model)
            checks.append(
                Check(
                    "lip-sync",
                    "ok" if found else "warn",
                    f"{model}: {found}" if found else f"{model}: бинарь не найден в PATH",
                )
            )
    return checks


def _stage_graph_checks() -> list[Check]:
    from pipeline import pipelines as pipelines_pkg
    from pipeline.registry import get_stage
    from pipeline.stages import import_errors, load_stages

    load_stages()
    errors = import_errors()
    checks: list[Check] = []
    for kind in pipelines_pkg.list_kinds():
        definition = pipelines_pkg.get_pipeline(kind)
        stages = pipelines_pkg.resolve_stages(kind, definition.default_export)
        missing = [name for name in stages if get_stage(name, kind) is None]
        if missing:
            checks.append(
                Check(
                    f"этапы:{kind}",
                    "fail",
                    f"не зарегистрированы: {', '.join(missing)}",
                    "; ".join(f"{module}: {message}" for module, message in errors.items())
                    or "проверьте пакеты pipeline.stages.*",
                )
            )
        else:
            checks.append(Check(f"этапы:{kind}", "ok", f"{len(stages)} этапов"))
    return checks


# -- output ------------------------------------------------------------------


def _command_version(argv: list[str]) -> str:
    try:
        result = subprocess.run(  # noqa: S603 - fixed binaries
            argv, capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return "версия неизвестна"
    text = (result.stdout or result.stderr or "").strip().splitlines()
    return text[0][:80] if text else "версия неизвестна"


def _print_human(report: DoctorReport, echo: Echo) -> None:
    icons = {"ok": "✓", "warn": "!", "fail": "✗"}
    echo("Проверка окружения pipeline:")
    for check in report.checks:
        echo(f" {icons.get(check.status, '?')} {check.name}: {check.detail}")
        if check.hint and check.status != "ok":
            echo(f"     → {check.hint}")
    echo(f"Итог: провалов {len(report.failures)}, предупреждений {len(report.warnings)}")
