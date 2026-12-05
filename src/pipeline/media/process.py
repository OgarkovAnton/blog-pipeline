"""Subprocess execution shared by all media stages.

Every external engine (ffmpeg, ffprobe, whisper-cli, clip, TTS/lip-sync
wrappers) goes through :func:`run_cmd` so that argv, exit code, duration and
the stderr tail end up in the stage log/report in one consistent way.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pipeline.errors import StageError
from pipeline.util import first_line, human_sec, read_text_tail

LogFn = Callable[[str], None]


@dataclass
class CmdResult:
    argv: list[str]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    duration_sec: float = 0.0
    engine: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def tail(self, lines: int = 20) -> str:
        text = self.stderr.strip() or self.stdout.strip()
        return "\n".join(text.splitlines()[-lines:])


def which(name: str) -> str | None:
    return shutil.which(name)


def require_binary(name: str, *, hint: str = "") -> str:
    path = which(name)
    if not path:
        message = f"не найден исполняемый файл «{name}»"
        if hint:
            message = f"{message} ({hint})"
        raise StageError(message)
    return path


def run_cmd(
    argv: Sequence[str],
    *,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    check: bool = True,
    log: LogFn | None = None,
    quiet: bool = False,
    stdin_text: str | None = None,
) -> CmdResult:
    """Run one command, streaming nothing by default and returning captured output.

    ``check=True`` raises :class:`StageError` with the stderr tail on a non-zero
    exit code — stages never have to format engine errors themselves.
    """
    argv = [str(part) for part in argv]
    if log and not quiet:
        log(f"$ {' '.join(argv)}")
    started = time.monotonic()
    try:
        completed = subprocess.run(  # noqa: S603 - argv is built by trusted stage code
            argv,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise StageError(f"команда не найдена: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise StageError(f"команда превысила таймаут {timeout} с: {argv[0]}") from exc
    duration = time.monotonic() - started
    result = CmdResult(
        argv=list(argv),
        returncode=completed.returncode,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
        duration_sec=duration,
    )
    if log and result.returncode != 0 and not quiet:
        tail = result.tail(10)
        if tail:
            log(tail)
    if check and not result.ok:
        detail = first_line(result.stderr) or first_line(result.stdout) or "без вывода"
        raise StageError(f"команда завершилась с кодом {result.returncode}: {argv[0]} — {detail}")
    return result


def engine_info(name: str, version_argv: Sequence[str] | None = None) -> dict[str, Any]:
    """Best-effort ``{"name", "version"}`` for run.json (never raises)."""
    info: dict[str, Any] = {"name": name}
    if version_argv:
        try:
            result = run_cmd(version_argv, check=False, quiet=True)
            text = first_line(result.stdout) or first_line(result.stderr)
            if text:
                info["version"] = (
                    text.split()[2] if name == "ffmpeg" and len(text.split()) > 2 else text
                )
        except StageError:
            pass
    return info


def tail_log(path: Path | str, lines: int = 20) -> str:
    return read_text_tail(path, max_lines=lines)


def format_duration(seconds: float) -> str:
    return human_sec(seconds)
